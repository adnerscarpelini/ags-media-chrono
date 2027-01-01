"""Conversões de mídias sintéticas, com releitura dos arquivos finais."""

import sys

import pytest
from amostras import criar_amostras, tem
from PIL import Image, PngImagePlugin

from ags_media_chrono.core.conversao import converter_lote, desfazer_conversao
from ags_media_chrono.core.exiftool import ExifTool
from ags_media_chrono.core.historico import listar_operacoes

pytestmark = pytest.mark.skipif(not tem("exiftool"), reason="ExifTool não instalado")


@pytest.fixture
def et():
    with ExifTool() as ferramenta:
        yield ferramenta


@pytest.mark.parametrize("nome", ["iphone_heic", "screenshot_png", "iphone_mov"])
def test_converter_com_metadados(tmp_path, et, nome):
    video = nome == "iphone_mov"
    if video and not tem("ffmpeg"):
        pytest.skip("FFmpeg não instalado")
    origem = criar_amostras(tmp_path, et)[nome]
    destino = origem.with_suffix(".mp4" if video else ".jpg")
    if video:
        assert et.gravar(origem, {"Keys:GPSCoordinates#": "-23.5505-046.6333+760.000/"}).ok
        tags = [
            "Keys:GPSCoordinates",
            "Keys:CreationDate",
            "QuickTime:CreateDate",
            "TrackCreateDate",
            "MediaCreateDate",
        ]
    else:
        assert et.gravar(
            origem,
            {
                "GPSLatitude": "23.5505",
                "GPSLatitudeRef": "S",
                "GPSLongitude": "46.6333",
                "GPSLongitudeRef": "W",
                "EXIF:DateTimeOriginal": "2021:01:01 10:00:00",
                "EXIF:OffsetTimeOriginal": "-03:00",
                "XMP:Title": "Férias",
            },
        ).ok
        tags = ["GPS:all", "EXIF:DateTimeOriginal", "EXIF:OffsetTimeOriginal", "XMP:Title"]
    if sys.platform == "win32":
        assert et.gravar(origem, {"FileCreateDate": "2019:03:01 12:00:00-03:00"}).ok
    original = origem.read_bytes()
    op = converter_lote(et, [origem])
    assert op.quantidade_ok == 1, op.entradas
    assert origem.read_bytes() == original
    assert destino.stat().st_mtime_ns == origem.stat().st_mtime_ns
    if sys.platform == "win32":
        tags.append("FileCreateDate")
    antes, depois = et.ler([origem, destino], tags)
    assert antes.tags and antes.tags == depois.tags
    if sys.platform == "win32":
        assert depois.tags["System:FileCreateDate"].startswith("2019:03:01")
    if video:
        assert "Keys:GPSCoordinates" in depois.tags and "Keys:CreationDate" in depois.tags
    else:
        assert "GPS:GPSLatitude" in depois.tags and "ExifIFD:DateTimeOriginal" in depois.tags
        with Image.open(destino) as foto:
            assert foto.format == "JPEG" and foto.size == (64, 48)
    [historico] = listar_operacoes()
    assert desfazer_conversao(historico)[0]["ok"]
    assert not destino.exists() and origem.read_bytes() == original


@pytest.mark.parametrize("com_exif", [True, False])
def test_data_nativa_do_png_sem_substituir_exif(tmp_path, et, com_exif):
    origem = tmp_path / "foto.png"
    info = PngImagePlugin.PngInfo()
    info.add_text("Creation Time", "2018-02-28T12:00:00-03:00")
    Image.new("RGB", (8, 8)).save(origem, pnginfo=info)
    if com_exif:
        assert et.gravar(origem, {"EXIF:DateTimeOriginal": "2015:12:25 18:00:00"}).ok
    op = converter_lote(et, [origem])
    assert op.quantidade_ok == 1, op.entradas
    [resultado] = et.ler(
        [origem.with_suffix(".jpg")], ["DateTimeOriginal", "XMP:CreateDate", "OffsetTimeOriginal"]
    )
    esperado = "2015:12:25 18:00:00" if com_exif else "2018:02:28 12:00:00"
    assert resultado.tags["ExifIFD:DateTimeOriginal"] == esperado
    assert resultado.tags["XMP-xmp:CreateDate"] == "2018:02:28 12:00:00-03:00"
    assert resultado.tags.get("ExifIFD:OffsetTimeOriginal") == (None if com_exif else "-03:00")


def test_conflito_falha_e_copia_editada(tmp_path, et):
    origem = tmp_path / "férias.png"
    Image.new("RGBA", (8, 8)).save(origem)
    existente = origem.with_suffix(".jpg")
    existente.write_bytes(b"existente")
    op = converter_lote(et, [tmp_path / "ausente.png", origem])
    assert [e["ok"] for e in op.entradas] == [False, True], op.entradas
    assert existente.read_bytes() == b"existente"
    copia = tmp_path / "férias (1).jpg"
    with Image.open(copia) as foto:
        assert foto.getpixel((0, 0)) == (255, 255, 255)
    copia.write_bytes(b"alterada")
    assert not desfazer_conversao(op)[0]["ok"]
    assert copia.read_bytes() == b"alterada" and not op.desfeita
    assert not list(tmp_path.glob(".chrono-*"))


def test_cancelar_e_rejeitar_animacao(tmp_path, et):
    origem = tmp_path / "foto.gif"
    quadros = [Image.new("RGB", (8, 8), cor) for cor in ("red", "blue")]
    quadros[0].save(origem, save_all=True, append_images=quadros[1:])
    op = converter_lote(et, [origem])
    assert not op.quantidade_ok and "quadros" in op.entradas[0]["mensagem"]
    foto = tmp_path / "foto.png"
    quadros[0].save(foto)
    op = converter_lote(et, [foto], cancelado=lambda: any(tmp_path.glob(".chrono-*")))
    assert not op.entradas and not listar_operacoes()
    assert sorted(tmp_path.iterdir()) == [origem, foto]
