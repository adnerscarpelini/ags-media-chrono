"""Conversão em cópias na pasta da mídia, com metadados e histórico."""

import hashlib
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageOps

from ags_media_chrono.core.exiftool import ErroExifTool, ExifTool
from ags_media_chrono.core.ferramentas import FerramentaNaoEncontrada, localizar
from ags_media_chrono.core.historico import Operacao, TipoOperacao
from ags_media_chrono.core.midias import EXTENSOES_FOTO, EXTENSOES_VIDEO
from ags_media_chrono.core.miniaturas import EXTENSOES_RAW

FOTOS = EXTENSOES_FOTO - EXTENSOES_RAW - {".jpg", ".jpeg"}
VIDEOS = EXTENSOES_VIDEO - {".mp4"}


def extensao_destino(arquivo: Path) -> str | None:
    extensao = arquivo.suffix.lower()
    if extensao in FOTOS:
        return ".jpg"
    if extensao in VIDEOS:
        return ".mp4"
    return None


def _foto(origem: Path, destino: Path) -> None:
    with Image.open(origem) as imagem:
        if getattr(imagem, "is_animated", False) or getattr(imagem, "n_frames", 1) > 1:
            raise ValueError("Imagem com vários quadros. O JPG só comporta uma imagem.")
        foto = ImageOps.exif_transpose(imagem)
        if "A" in foto.getbands() or "transparency" in foto.info:
            rgba = foto.convert("RGBA")
            rgb = Image.new("RGB", foto.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
        else:
            rgb = foto.convert("RGB")
        rgb.save(destino, "JPEG", quality=95, subsampling=0)


def _video(origem: Path, destino: Path, cancelado: Callable[[], bool]) -> None:
    # Primeiro tente trocar só o contêiner. Áudio PCM de MOV, por exemplo, pode exigir AAC.
    base = [
        str(localizar("ffmpeg")), "-nostdin", "-loglevel", "error", "-xerror", "-y",
        "-i", str(origem), "-map", "0:V", "-map", "0:a?", "-map_metadata", "0",
    ]  # fmt: skip
    for codecs in (
        ["-c", "copy"],
        ["-c:v", "copy", "-c:a", "aac"],
        ["-c:v", "h264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
    ):
        with subprocess.Popen(
            [*base, *codecs, str(destino)],
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        ) as processo:
            while True:
                try:
                    _, erro = processo.communicate(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    if cancelado():
                        processo.kill()
                        processo.communicate()
                        return
            if processo.returncode == 0:
                return
    raise ValueError(erro.decode("utf-8", errors="replace").strip() or "Falha no FFmpeg.")


def _copiar_metadados(et: ExifTool, origem: Path, destino: Path) -> str:
    tags = ["-FileModifyDate"]
    if origem.suffix.lower() == ".png":
        # Só preenche campos ausentes. Uma captura EXIF pode ser anterior à criação do PNG.
        [leitura] = et.ler(
            [origem], ["PNG:CreationTime", "EXIF:DateTimeOriginal", "XMP:CreateDate"]
        )
        if leitura.erro:
            raise ErroExifTool(leitura.erro)
        criacao = leitura.tags.get("PNG:CreationTime")
        if criacao and "XMP-xmp:CreateDate" not in leitura.tags:
            tags.append("-XMP-xmp:CreateDate<PNG:CreationTime")
        if criacao and "ExifIFD:DateTimeOriginal" not in leitura.tags:
            tags.append("-EXIF:DateTimeOriginal<PNG:CreationTime")
            if re.search(r"(?:Z|[+-]\d\d:?\d\d)$", str(criacao)):
                tags.append("-EXIF:OffsetTimeOriginal<PNG:CreationTime")
    tags.append("-XMP:all")
    if destino.suffix == ".jpg":
        # Os pixels já estão na orientação correta. Evita girar de novo no visualizador.
        tags.extend(["-EXIF:all", "-IPTC:all", "-ICC_Profile", "--Orientation", "--ThumbnailImage"])
    else:
        tags.extend(
            [
                "-Keys:all",
                "-ItemList:all",
                "-UserData:all",
                "-QuickTime:CreateDate",
                "-QuickTime:ModifyDate",
                "-TrackCreateDate",
                "-TrackModifyDate",
                "-MediaCreateDate",
                "-MediaModifyDate",
            ]
        )
    if sys.platform == "win32":
        tags.append("-FileCreateDate")
    resultado = et.gravar(destino, {}, args_extras=["-TagsFromFile", str(origem.absolute()), *tags])
    if not resultado.ok:
        raise ErroExifTool("; ".join(resultado.erros))
    return "\n".join(resultado.avisos)


def _assinatura(arquivo: Path) -> str:
    with arquivo.open("rb") as dados:
        return hashlib.file_digest(dados, "sha256").hexdigest()


def _publicar(temporario: Path, destino: Path) -> Path:
    """Publica a cópia completa sem substituir um destino criado durante a conversão."""
    numero = 0
    while True:
        caminho = destino if not numero else destino.with_stem(f"{destino.stem} ({numero})")
        try:
            if sys.platform == "win32":
                temporario.rename(caminho)
            else:
                os.link(temporario, caminho)
            return caminho
        except FileExistsError:
            numero += 1


def converter_lote(
    et: ExifTool,
    arquivos: list[Path],
    *,
    progresso: Callable[[int, int, Path], None] | None = None,
    cancelado: Callable[[], bool] = lambda: False,
) -> Operacao:
    operacao = Operacao(TipoOperacao.CONVERTER)
    for i, origem in enumerate(arquivos, 1):
        if cancelado():
            break
        if progresso:
            progresso(i, len(arquivos), origem)
        entrada = {"arquivo": str(origem), "ok": False}
        try:
            extensao = extensao_destino(origem)
            if not extensao:
                raise ValueError("Formato de origem incompatível.")
            antes = origem.stat()
            with TemporaryDirectory(dir=origem.parent, prefix=".chrono-") as pasta:
                temporario = Path(pasta) / f"copia{extensao}"
                if extensao == ".jpg":
                    _foto(origem, temporario)
                else:
                    _video(origem, temporario, cancelado)
                if cancelado():
                    break
                aviso = _copiar_metadados(et, origem, temporario)
                os.utime(temporario, ns=(antes.st_atime_ns, antes.st_mtime_ns))
                assinatura = _assinatura(temporario)
                if cancelado():
                    break
                destino = _publicar(temporario, origem.with_suffix(extensao))
                entrada.update(ok=True, destino=str(destino), assinatura=assinatura, mensagem=aviso)
        except (
            OSError,
            ValueError,
            ErroExifTool,
            FerramentaNaoEncontrada,
            Image.DecompressionBombError,
        ) as erro:
            entrada["mensagem"] = str(erro)
        operacao.entradas.append(entrada)
    if operacao.quantidade_ok:
        operacao.salvar()
    return operacao


def desfazer_conversao(
    operacao: Operacao,
    *,
    progresso: Callable[[int, int, Path], None] | None = None,
    cancelado: Callable[[], bool] = lambda: False,
) -> list[dict]:
    """Remove apenas cópias intactas, mantendo no histórico as que precisam de revisão."""
    pendentes = [e for e in operacao.entradas if e["ok"] and not e.get("removida")]
    resultados = []
    for i, entrada in enumerate(pendentes, 1):
        if cancelado():
            break
        destino = Path(entrada["destino"])
        if progresso:
            progresso(i, len(pendentes), destino)
        resultado = {"arquivo": str(destino), "ok": False}
        try:
            if not Path(entrada["arquivo"]).is_file():
                raise ValueError("Original ausente. Cópia preservada.")
            if destino.is_symlink() or _assinatura(destino) != entrada["assinatura"]:
                raise ValueError("Cópia alterada após a conversão. Arquivo preservado.")
            destino.unlink()
            entrada["removida"] = resultado["ok"] = True
        except (OSError, ValueError) as erro:
            resultado["mensagem"] = str(erro)
        resultados.append(resultado)
    operacao.desfeita = all(e.get("removida") for e in pendentes)
    operacao.salvar()
    return resultados
