"""Fluxo completo na janela: ler datas -> gravar -> status -> desfazer."""

from datetime import datetime, timedelta, timezone

import pytest
from amostras import criar_amostras, tem
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from ags_media_chrono.core.datas import ler_datas
from ags_media_chrono.core.escolhas import Status, escolha_especifica
from ags_media_chrono.core.exiftool import ExifTool
from ags_media_chrono.core.gravacao import OpcoesGravacao
from ags_media_chrono.core.historico import listar_operacoes
from ags_media_chrono.ui.aplicacao import DialogoAplicar, DialogoHistorico, DialogoRelatorio
from ags_media_chrono.ui.main_window import MainWindow

BRT = timezone(timedelta(hours=-3))
NOVA = datetime(2024, 2, 29, 15, 45, 30, tzinfo=BRT)

pytestmark = pytest.mark.skipif(not tem("exiftool"), reason="ExifTool não instalado")


def _esperar(sinal, condicao=lambda: True, timeout_ms=20_000):
    loop = QEventLoop()

    def verificar(*_):
        if condicao():
            loop.quit()

    sinal.connect(verificar)
    QTimer.singleShot(timeout_ms, loop.quit)
    loop.exec()
    sinal.disconnect(verificar)


@pytest.fixture
def janela(qapp, tmp_path):
    pasta = tmp_path / "midias"
    with ExifTool() as et:
        amostras = criar_amostras(pasta, et)
    for extra in ("bmp", "avi"):  # deixa só formatos com metadados
        if extra in amostras:
            amostras.pop(extra).unlink()
    j = MainWindow()
    j.abrir_pasta(pasta)
    total = len(amostras)
    _esperar(j.leitor.lote, lambda: sum(
        j.galeria.modelo.estado(m.caminho).lido for m in j.galeria.modelo.midias()
    ) == total)  # fmt: skip
    yield j, amostras
    j.close()


def _status(j):
    m = j.galeria.modelo
    return {x.caminho.name: m.estado(x.caminho).status for x in m.midias()}


def test_gravar_e_desfazer_pela_janela(janela):
    j, amostras = janela
    modelo = j.galeria.modelo
    whatsapp = amostras["whatsapp_jpg"]
    modelo.definir_escolha(whatsapp, escolha_especifica(NOVA))
    prontos = set(j.arquivos_prontos())
    assert whatsapp in prontos and amostras["iphone_jpg"] in prontos
    assert amostras["screenshot_png"] not in prontos  # pendente: fica de fora

    assert j.aplicar_datas(OpcoesGravacao())
    _esperar(j.trabalho.terminado)
    status = _status(j)
    assert all(status[p.name] == Status.APLICADO for p in prontos), status
    assert status[amostras["screenshot_png"].name] == Status.PENDENTE
    assert isinstance(j.relatorio, DialogoRelatorio)
    assert j.relatorio.lista.topLevelItemCount() == len(prontos)

    with ExifTool() as et:
        [d] = ler_datas([whatsapp], et)
    assert d.hora_local(d.captura_sugerida()) == NOVA

    [op] = listar_operacoes()
    assert op.quantidade_ok == len(prontos)
    assert j.desfazer_ultima(confirmar=False)
    _esperar(j.trabalho.terminado)
    with ExifTool() as et:
        [d] = ler_datas([whatsapp], et)
    assert d.captura_sugerida() is None  # voltou a não ter data de captura
    assert listar_operacoes()[0].desfeita
    _esperar(j.leitor.lote, lambda: j.galeria.modelo.estado(whatsapp).lido)
    assert _status(j)[whatsapp.name] == Status.PENDENTE
    assert _status(j)[amostras["iphone_jpg"].name] == Status.SUGERIDA


def test_dialogos_de_opcoes_e_historico(janela):
    j, _ = janela
    dialogo = DialogoAplicar(3)
    opcoes = dialogo.opcoes()
    assert opcoes.grupos and not opcoes.backup
    for caixa in dialogo.caixas.values():
        caixa.setChecked(False)
    assert not dialogo.opcoes().grupos
    historico = DialogoHistorico()
    assert historico.lista.topLevelItemCount() == 1  # "nenhuma alteração"
    assert not historico.botao_desfazer.isEnabled()


def _focar(janela, arquivo):
    grade = janela.galeria.grade
    indice = next(
        grade.model().index(i, 0)
        for i in range(grade.model().rowCount())
        if grade.model().index(i, 0).data() == arquivo.name
    )
    grade.setCurrentIndex(indice)


def test_aplicar_data_em_png_sem_metadados(janela):
    j, amostras = janela
    arquivo = amostras["screenshot_png"]
    _focar(j, arquivo)
    assert not j.painel_datas.botao_aplicar.isEnabled()
    j.painel_datas.radio_atual.click()
    assert j.painel_datas.botao_aplicar.isEnabled()
    assert j.arquivos_escolhidos() == [arquivo]
    final = j.galeria.modelo.estado(arquivo).escolha.final
    assert j.aplicar_datas(OpcoesGravacao(), somente_escolhidas=True)
    _esperar(j.trabalho.terminado)
    assert _status(j)[arquivo.name] == Status.APLICADO
    with ExifTool() as et:
        [datas] = ler_datas([arquivo], et)
    criacao = next(c for c in datas.candidatas if c.campo == "PNG:CreationTime")
    assert criacao.valor == final


def test_f5_atualiza_e_mantem_escolha_inclusive_filtrada(janela, qapp):
    j, amostras = janela
    manter = amostras["iphone_jpg"]
    removida = amostras["screenshot_png"]
    _focar(j, manter)
    j.painel_datas.radio_atual.click()
    escolha = j.galeria.modelo.estado(manter).escolha
    removida.unlink()
    nova = manter.with_name("nova.jpg")
    nova.write_bytes(manter.read_bytes())
    j.galeria.busca.setText("nova")
    j.show()
    qapp.processEvents()
    QTest.keyClick(j.galeria.grade, Qt.Key.Key_F5)
    _esperar(j.carregador.concluido)
    modelo = j.galeria.modelo
    assert modelo.midia_por_caminho(nova) and not modelo.midia_por_caminho(removida)
    assert j.galeria.grade.model().rowCount() == 1
    assert j.arquivos_escolhidos() == [manter] and modelo.estado(manter).escolha == escolha
    manter.write_bytes(nova.read_bytes() + b" ")
    j.acao_atualizar.trigger()
    _esperar(j.carregador.concluido)
    assert not j.arquivos_escolhidos()


def test_delete_apenas_na_grade_com_selecao_e_confirmacao(janela, qapp, monkeypatch):
    from pathlib import Path

    from ags_media_chrono.ui import aplicacao

    j, amostras = janela
    alvo = amostras["screenshot_png"]
    grade = j.galeria.grade
    j.show()
    qapp.processEvents()
    lixeira = alvo.parent / "lixeira_de_teste"
    lixeira.mkdir()
    chamadas = []

    class ArquivoTeste:
        def __init__(self, nome):
            self.arquivo = Path(nome)

        def moveToTrash(self):
            chamadas.append(self.arquivo)
            self.arquivo.rename(lixeira / self.arquivo.name)
            return True

    monkeypatch.setattr(aplicacao, "QFile", ArquivoTeste)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    grade.clearSelection()
    assert not j.excluir_selecionados()
    _focar(j, alvo)
    grade.setFocus()
    QTest.keyClick(grade, Qt.Key.Key_Delete)
    assert not chamadas and alvo.exists()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    j.galeria.busca.setFocus()
    QTest.keyClick(j.galeria.busca, Qt.Key.Key_Delete)
    assert not chamadas and alvo.exists()
    grade.setFocus()
    resultados = []
    j.trabalho.terminado.connect(lambda r, _: resultados.append(r))
    QTest.keyClick(grade, Qt.Key.Key_Delete)
    assert j._tipo_trabalho == "excluir"
    _esperar(j.trabalho.terminado)
    assert chamadas == [alvo] and not alvo.exists(), resultados
    assert j.galeria.modelo.midia_por_caminho(alvo) is None
    assert all(p.exists() for p in amostras.values() if p != alvo)

    # Uma falha parcial mantém a mídia com erro visível e o restante segue para a Lixeira.
    j.galeria.busca.setText("IMG_000")
    grade.selectAll()
    selecionados = set(j.arquivos_alvo())
    assert len(selecionados) >= 2
    falha = amostras["iphone_jpg"]
    assert falha in selecionados
    avisos = []

    class ComFalha(ArquivoTeste):
        def moveToTrash(self):
            return False if self.arquivo == falha else super().moveToTrash()

        def errorString(self):
            return "Em uso"

    monkeypatch.setattr(aplicacao, "QFile", ComFalha)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: avisos.append(args[-1]))
    assert j.excluir_selecionados()
    _esperar(j.trabalho.terminado)
    assert falha.is_file() and j.galeria.modelo.midia_por_caminho(falha)
    assert falha.name in avisos[0]
    assert all(not arquivo.exists() for arquivo in selecionados - {falha})
    assert amostras["whatsapp_jpg"].exists()

    # A exclusão da última mídia mostra a pasta vazia. F5 continua disponível.
    j.galeria.busca.clear()
    grade.selectAll()
    monkeypatch.setattr(aplicacao, "QFile", ArquivoTeste)
    assert j.excluir_selecionados()
    _esperar(j.trabalho.terminado)
    assert j.galeria.modelo.rowCount() == 0
    assert j.galeria.pilha.currentIndex() == 0
    assert not j.acao_excluir.isEnabled() and j.acao_atualizar.isEnabled()


def test_aplicar_escolhidas_fora_da_selecao_e_do_filtro(janela, monkeypatch):
    j, amostras = janela
    heic, foto = amostras["iphone_heic"], amostras["whatsapp_jpg"]
    assert not j.acao_aplicar_escolhidas.isEnabled()
    _focar(j, heic)
    j.painel_datas.grupo.checkedButton().click()
    assert j.arquivos_escolhidos() == [heic]
    _focar(j, foto)
    j.painel_datas.radio_atual.click()
    assert j.acao_aplicar_escolhidas.text().endswith("(2)")
    j.galeria.proxy.definir_texto("IMG_0002")
    _focar(j, amostras["iphone_jpg"])
    monkeypatch.setattr(DialogoAplicar, "exec", lambda self: True)
    j.acao_aplicar_escolhidas.trigger()
    _esperar(j.trabalho.terminado)
    [op] = listar_operacoes()
    assert {e["arquivo"] for e in op.entradas} == {str(heic), str(foto)}
    assert op.quantidade_ok == 2
    assert not j.acao_aplicar_escolhidas.isEnabled()
    assert _status(j)[amostras["iphone_jpg"].name] == Status.SUGERIDA


def test_converter_selecao_e_desfazer_sem_perder_escolhas(janela, monkeypatch):
    j, amostras = janela
    origem = amostras["screenshot_png"]
    destino = origem.with_suffix(".jpg")
    assert not j.acao_converter.isEnabled()
    _focar(j, origem)
    j.painel_datas.radio_atual.click()
    assert j.acao_converter.text() == "Converter para JPG…"
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    assert not j.converter_selecionados()
    assert not destino.exists()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    j.acao_converter.trigger()
    _esperar(j.trabalho.terminado)
    assert destino.is_file() and j.galeria.modelo.midia_por_caminho(destino)
    assert j.arquivos_escolhidos() == [origem]
    assert j.desfazer_ultima(confirmar=False)
    _esperar(j.trabalho.terminado)
    assert not destino.exists() and j.galeria.modelo.midia_por_caminho(destino) is None
    assert j.arquivos_escolhidos() == [origem]


def test_aplicar_e_renomear_em_seguida(janela, monkeypatch):
    j, amostras = janela
    chamadas = []
    monkeypatch.setattr(j, "renomear_arquivos", lambda alvos, dialogo=None: chamadas.append(alvos))
    j.galeria.grade.selectionModel().clearSelection()
    assert j.acao_aplicar_renomear.isEnabled()
    assert j.aplicar_datas(OpcoesGravacao(), renomear_depois=True)
    _esperar(j.trabalho.terminado)
    loop = QEventLoop()
    QTimer.singleShot(200, loop.quit)  # o renomear abre logo depois do relatório
    loop.exec()
    [alvos] = chamadas
    modelo = j.galeria.modelo
    aplicados = {m.caminho for m in modelo.midias()
                 if modelo.estado(m.caminho).status == Status.APLICADO}  # fmt: skip
    assert set(alvos) == aplicados and amostras["iphone_jpg"] in aplicados
    dialogo = DialogoAplicar(2, renomear_depois=True)
    assert dialogo.caixa_renomear.isChecked()
