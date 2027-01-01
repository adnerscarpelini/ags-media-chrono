"""Fluxo completo na janela: ler datas -> gravar -> status -> desfazer."""

from datetime import datetime, timedelta, timezone

import pytest
from amostras import criar_amostras, tem
from PySide6.QtCore import QEventLoop, QTimer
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
