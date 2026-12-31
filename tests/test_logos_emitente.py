"""Logotipo do emitente: cadastro por tenant e documento, e o uso dele nos impressos."""

from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import logging
import random
import re
import struct
import threading
import uuid
import zlib
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.api import deps
from app.api.v1 import logos
from app.cadastro import logos as leitura_da_logo
from app.cadastro.logos import documento_do_emitente, logo_do_emitente
from app.consumidores import contexto as contexto_consumidor
from app.consumidores import service as consumidores
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.logging import configurar_logging
from app.core.security import hash_api_key
from app.danfe import base
from app.danfe.logo import (
    LIMITE_BYTES,
    LIMITE_VARREDURAS,
    LogoRecusada,
    MotivoRecusa,
    abrir_logo,
    regravar_logo,
)
from app.danfe.nfe import registrar_todas
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.logo_emitente import LogoEmitente
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.tenants import chaves
from PIL import Image, PngImagePlugin
from pypdf import PdfReader
from sqlalchemy import func, select, text, update

from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin, vincular
from tests.danfe_casos import logo_de_exemplo, simples
from tests.impressos_comum import XML_POR_REPRESENTACAO
from tests.nfe_comum import tenant_com_escopo

CNPJ = "11222333000181"
CNPJ_ALFA = "12ABC34501DE35"
CPF = "11144477735"
APP = Path(__file__).parents[1] / "app"


def _imagem(formato: str, tamanho=(40, 30), modo: str = "RGB", **opcoes) -> bytes:
    saida = BytesIO()
    Image.new(modo, tamanho, "navy" if modo == "RGB" else None).save(saida, formato, **opcoes)
    return saida.getvalue()


def _b64(conteudo: bytes) -> str:
    return base64.b64encode(conteudo).decode("ascii")


def _rota(documento: str = CNPJ) -> str:
    return f"/v1/me/logos/{documento}"


async def _enviar(cliente, cab, conteudo: bytes, documento: str = CNPJ, **extra):
    return await cliente.put(
        _rota(documento), json={"imagem_base64": _b64(conteudo), **extra}, headers=cab
    )


def _bomba() -> bytes:
    """PNG de poucos bytes que declara 100.000 x 100.000 pixels."""

    def pedaco(tipo: bytes, dados: bytes) -> bytes:
        return (
            struct.pack(">I", len(dados))
            + tipo
            + dados
            + struct.pack(">I", zlib.crc32(tipo + dados))
        )

    cabecalho = struct.pack(">IIBBBBB", 100_000, 100_000, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + pedaco(b"IHDR", cabecalho)
        + pedaco(b"IDAT", zlib.compress(b"\0"))
        + pedaco(b"IEND", b"")
    )


@pytest.fixture
async def dono(cliente):
    return (await tenant_com_escopo(cliente))["cabecalho"]


async def _linhas(sessao_db) -> list[LogoEmitente]:
    sessao_db.expire_all()
    return list(await sessao_db.scalars(select(LogoEmitente)))


# --------------------------------------------------------------------------- cadastro


async def test_guarda_consulta_reenvia_troca_e_remove(cliente, sessao_db, dono) -> None:
    original = _imagem("PNG", (1600, 1200))
    criada = await _enviar(cliente, dono, original, referencia="loja 1")
    assert criada.status_code == 201, criada.text
    dados = criada.json()
    assert dados == {
        "tem_logo": True,
        "documento": CNPJ,
        "sha256": hashlib.sha256(original).hexdigest(),
        "formato": "PNG",
        "largura": 1600,
        "altura": 1200,
        "bytes": len(original),
        "atualizado_em": dados["atualizado_em"],
    }
    assert (await cliente.get(_rota(), headers=dono)).json() == dados

    for extra in ({}, {"referencia": "loja 1"}):
        repetida = await _enviar(cliente, dono, original, **extra)
        assert repetida.status_code == 200 and repetida.json() == dados
    (linha,) = await _linhas(sessao_db)
    assert linha.referencia == "loja 1"
    outra_referencia = await _enviar(cliente, dono, original, referencia="outra")
    assert outra_referencia.status_code == 200
    assert outra_referencia.json() | {"atualizado_em": None} == dados | {"atualizado_em": None}
    dados = outra_referencia.json()
    (linha,) = await _linhas(sessao_db)
    assert linha.referencia == "outra"
    assert linha.imagem != original and Image.open(BytesIO(linha.imagem)).size == (600, 450)

    nova = _imagem("JPEG")
    trocada = await _enviar(cliente, dono, nova)
    assert trocada.status_code == 200, trocada.text
    assert trocada.json()["formato"] == "JPEG"
    assert trocada.json()["atualizado_em"] > dados["atualizado_em"]
    assert len(await _linhas(sessao_db)) == 1

    for _ in range(2):
        assert (await cliente.delete(_rota(), headers=dono)).status_code == 204
    assert (await cliente.get(_rota(), headers=dono)).json() == {"tem_logo": False}


async def test_trilha_registra_sem_a_imagem_e_sem_cpf(cliente, sessao_db, dono) -> None:
    imagem = _imagem("PNG")
    for documento in (CNPJ, CPF):
        assert (await _enviar(cliente, dono, imagem, documento)).status_code == 201
        assert (await cliente.delete(_rota(documento), headers=dono)).status_code == 204
    eventos = list(
        await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.recurso_tipo == "logo_emitente")
        )
    )
    assert (
        sorted(e.acao for e in eventos)
        == ["logo_emitente.apagar"] * 2 + ["logo_emitente.gravar"] * 2
    )
    assert {e.detalhe["sha256"] for e in eventos} == {hashlib.sha256(imagem).hexdigest()}
    assert all(set(e.detalhe) == {"sha256"} for e in eventos)
    assert [e.recurso_id for e in eventos].count(CNPJ) == 2
    assert CPF not in repr([(e.recurso_id, e.detalhe) for e in eventos])


@pytest.mark.parametrize(("documento", "guardado"), [(CNPJ_ALFA.lower(), CNPJ_ALFA), (CPF, CPF)])
async def test_cnpj_alfanumerico_e_cpf(cliente, dono, documento, guardado) -> None:
    criada = await _enviar(cliente, dono, _imagem("PNG"), documento)
    assert criada.status_code == 201 and criada.json()["documento"] == guardado
    assert (await cliente.get(_rota(guardado), headers=dono)).json()["tem_logo"] is True


@pytest.mark.parametrize(
    "documento", ["11222333000180", "11.222.333.0001-81", "123", "1122233300018A", "x" * 40]
)
async def test_documento_invalido(cliente, dono, documento) -> None:
    """Nas três rotas: "sem logo" e "removida" diriam que o documento foi procurado."""
    for recusada in (
        await _enviar(cliente, dono, _imagem("PNG"), documento),
        await cliente.get(_rota(documento), headers=dono),
        await cliente.delete(_rota(documento), headers=dono),
    ):
        assert recusada.status_code == 422 and recusada.json()["codigo"] == "PEDIDO_INVALIDO"


RECUSAS = {
    "gif-com-nome-de-png": (lambda: _imagem("GIF"), "LOGO_FORMATO_NAO_ACEITO"),
    "bmp": (lambda: _imagem("BMP"), "LOGO_FORMATO_NAO_ACEITO"),
    "tiff": (lambda: _imagem("TIFF"), "LOGO_FORMATO_NAO_ACEITO"),
    "tiff-modo-I": (lambda: _imagem("TIFF", modo="I"), "LOGO_FORMATO_NAO_ACEITO"),
    "webp": (lambda: _imagem("WEBP"), "LOGO_FORMATO_NAO_ACEITO"),
    "svg": (lambda: b"<svg xmlns='http://www.w3.org/2000/svg'/>", "LOGO_FORMATO_NAO_ACEITO"),
    "vazio": (lambda: b"", "LOGO_FORMATO_NAO_ACEITO"),
    "png-truncado": (lambda: logo_de_exemplo()[:200], "LOGO_ILEGIVEL"),
    "jpeg-truncado": (lambda: logo_de_exemplo("JPEG")[:900], "LOGO_ILEGIVEL"),
    "um-byte-acima": (
        lambda: _imagem("PNG").ljust(LIMITE_BYTES + 1, b"\0"),
        "LOGO_GRANDE_DEMAIS",
    ),
    "muito-acima": (lambda: b"\0" * (LIMITE_BYTES + 100), "LOGO_GRANDE_DEMAIS"),
    "pixels": (lambda: _imagem("PNG", (2001, 2000), "1"), "LOGO_PIXELS_DEMAIS"),
    "bomba": (_bomba, "LOGO_PIXELS_DEMAIS"),
}


@pytest.mark.parametrize("caso", sorted(RECUSAS))
async def test_recusa_com_codigo_proprio_e_a_anterior_continua(cliente, dono, caso) -> None:
    anterior = (await _enviar(cliente, dono, _imagem("PNG"))).json()
    conteudo, codigo = RECUSAS[caso]
    recusada = await _enviar(cliente, dono, conteudo())
    assert recusada.status_code == 422, recusada.text
    assert recusada.json()["codigo"] == codigo
    assert (await cliente.get(_rota(), headers=dono)).json() == anterior


@pytest.mark.parametrize("texto", ["isto não é base64", "abc", "iVBO Rw0K", "çç=="])
async def test_base64_invalido(cliente, dono, texto) -> None:
    recusada = await cliente.put(_rota(), json={"imagem_base64": texto}, headers=dono)
    assert recusada.status_code == 422 and recusada.json()["codigo"] == "LOGO_ILEGIVEL"


async def test_base64_longo_demais_nem_e_decodificado(cliente, dono, monkeypatch) -> None:
    monkeypatch.setattr(logos.base64, "b64decode", lambda *a, **k: pytest.fail("decodificou"))
    recusada = await cliente.put(
        _rota(), json={"imagem_base64": "A" * (logos.MAIOR_BASE64 + 1)}, headers=dono
    )
    assert recusada.json()["codigo"] == "LOGO_GRANDE_DEMAIS"


async def test_no_limite_de_bytes_passa_apesar_do_teto_padrao_do_corpo(cliente, dono) -> None:
    cheia = _imagem("PNG").ljust(LIMITE_BYTES, b"\0")
    assert (await _enviar(cliente, dono, cheia)).status_code == 201


async def test_corpo_acima_do_teto_da_rota(cliente, dono) -> None:
    recusada = await cliente.put(
        _rota(), json={"imagem_base64": "A" * (2 * 1024 * 1024)}, headers=dono
    )
    assert recusada.status_code == 413 and recusada.json()["codigo"] == "CORPO_GRANDE_DEMAIS"


@pytest.mark.parametrize("corpo", [{}, {"imagem_base64": "A", "x": 1}, {"referencia": "a" * 121}])
async def test_corpo_fora_do_modelo(cliente, dono, corpo) -> None:
    assert (await cliente.put(_rota(), json=corpo, headers=dono)).status_code == 422


@pytest.mark.parametrize("tamanho", [(1, 1), (4000, 1), (1, 4000)])
async def test_imagem_minima_e_muito_comprida(cliente, sessao_db, dono, tamanho) -> None:
    criada = await _enviar(cliente, dono, _imagem("PNG", tamanho))
    assert criada.status_code == 201, criada.text
    assert (criada.json()["largura"], criada.json()["altura"]) == tamanho
    (linha,) = await _linhas(sessao_db)
    assert base.gerar("nfe", simples(1), formato="danfe", logo=linha.imagem).startswith(b"%PDF")


def test_copia_que_passaria_do_teto_sai_em_jpeg_e_reabre() -> None:
    ruido = Image.frombytes("RGB", (600, 600), random.Random(1).randbytes(600 * 600 * 3))
    saida = BytesIO()
    ruido.save(saida, "JPEG", quality=90, subsampling=0)
    assert len(saida.getvalue()) <= LIMITE_BYTES
    nova = regravar_logo(saida.getvalue())
    assert nova.imagem.startswith(b"\xff\xd8\xff") and len(nova.imagem) <= LIMITE_BYTES
    assert abrir_logo(nova.imagem).size == (600, 600)


def test_cinza_de_16_bits_mantem_o_tom() -> None:
    saida = BytesIO()
    Image.new("I;16", (3, 3), 0x8000).save(saida, "PNG")
    assert abrir_logo(saida.getvalue()).getpixel((0, 0)) == (128, 128, 128)


def test_orientacao_da_foto_e_aplicada_antes_de_o_exif_sair() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # girar 90 graus
    nova = regravar_logo(_imagem("JPEG", (40, 30), exif=exif))
    assert abrir_logo(nova.imagem).size == (30, 40) and (nova.largura, nova.altura) == (40, 30)


def test_bomba_que_a_biblioteca_recusa_na_abertura_e_de_pixels() -> None:
    with pytest.raises(Exception) as recusa:
        regravar_logo(_bomba())
    assert recusa.value.motivo is MotivoRecusa.PIXELS


async def test_dois_envios_simultaneos_nao_duplicam(cliente, sessao_db, dono, monkeypatch) -> None:
    """Sem a trava, os dois leriam "não existe" antes de qualquer gravação: a barreira força o encontro."""
    buscar = logos._buscar
    barreira = asyncio.Barrier(2)

    async def buscar_e_esperar_o_outro(*args):
        achado = await buscar(*args)
        try:
            async with asyncio.timeout(1):
                await barreira.wait()
        except (TimeoutError, asyncio.BrokenBarrierError):
            pass
        return achado

    monkeypatch.setattr(logos, "_buscar", buscar_e_esperar_o_outro)
    imagem = _imagem("PNG")
    respostas = await asyncio.gather(*(_enviar(cliente, dono, imagem) for _ in range(2)))
    assert sorted(r.status_code for r in respostas) == [200, 201]
    assert len(await _linhas(sessao_db)) == 1


# --------------------------------------------------------------------------- varreduras do JPEG


def _progressivo(varreduras: int, modo: str = "RGB") -> bytes:
    """JPEG progressivo com a última varredura (e o que vem antes dela) repetida até `varreduras`."""
    saida = BytesIO()
    Image.new(modo, (64, 64)).save(saida, "JPEG", progressive=True)
    conteudo = saida.getvalue()
    fim = conteudo.rindex(b"\xff\xd9")
    ultima = conteudo[conteudo.rindex(b"\xff\xda", 0, fim) : fim]
    faltam = varreduras - conteudo.count(b"\xff\xda")
    assert faltam >= 0
    return conteudo[:fim] + ultima * faltam + conteudo[fim:]


@pytest.mark.parametrize("modo", ["L", "RGB", "CMYK"])
def test_jpeg_progressivo_comum_passa(modo) -> None:
    saida = BytesIO()
    Image.new(modo, (64, 64)).save(saida, "JPEG", progressive=True)
    assert regravar_logo(saida.getvalue()).formato == "JPEG"


def test_jpeg_no_teto_de_varreduras_passa() -> None:
    assert regravar_logo(_progressivo(LIMITE_VARREDURAS)).formato == "JPEG"


@pytest.mark.parametrize("sobra", [b"", b"\xff", b"\xff\x00\xff\xd0", b"\xff\x01"])
def test_jpeg_acima_do_teto_e_recusado_sem_abrir(monkeypatch, sobra) -> None:
    conteudo = _progressivo(LIMITE_VARREDURAS + 1)
    # Bytes soltos antes de um marcador, como o decodificador os tolera, não escondem a varredura.
    conteudo = conteudo.replace(b"\xff\xda", sobra + b"\xff\xda")
    monkeypatch.setattr(Image, "open", lambda *a, **k: pytest.fail("abriu"))
    with pytest.raises(LogoRecusada) as recusa:
        regravar_logo(conteudo)
    assert recusa.value.motivo is MotivoRecusa.ILEGIVEL and "varreduras" in str(recusa.value)


def test_miniatura_dentro_de_um_segmento_e_o_que_vem_depois_do_fim_nao_contam() -> None:
    """A miniatura do EXIF tem os próprios marcadores: ficam dentro do segmento, que o decodificador pula."""
    foto = _progressivo(LIMITE_VARREDURAS)
    dados = b"\xff\xda" * (LIMITE_VARREDURAS + 1)
    comentario = b"\xff\xfe" + struct.pack(">H", len(dados) + 2) + dados
    depois = b"\xff\xda\x00\x02" * (LIMITE_VARREDURAS + 1)
    assert regravar_logo(foto[:2] + comentario + foto[2:] + depois).formato == "JPEG"


@pytest.mark.parametrize("cauda", [b"", b"\xff\xe0", b"\xff\xe0\x00"])
def test_jpeg_cortado_no_meio_de_um_marcador_e_ilegivel(cauda) -> None:
    with pytest.raises(LogoRecusada) as recusa:
        regravar_logo(b"\xff\xd8\xff\xe0\x00\x00" + cauda)
    assert recusa.value.motivo is MotivoRecusa.ILEGIVEL


async def test_rota_recusa_varreduras_demais(cliente, dono) -> None:
    anterior = (await _enviar(cliente, dono, _imagem("PNG"))).json()
    recusada = await _enviar(cliente, dono, _progressivo(LIMITE_VARREDURAS + 1))
    assert recusada.status_code == 422 and recusada.json()["codigo"] == "LOGO_ILEGIVEL"
    assert (await cliente.get(_rota(), headers=dono)).json() == anterior


# --------------------------------------------------------------------------- admissão


@pytest.fixture
def decodificador_preso(monkeypatch):
    """Segura a decodificação de quem enviar `PRESA`; as outras imagens seguem."""
    presa = _imagem("PNG", (7, 7))
    comecou, soltar = threading.Event(), threading.Event()

    def regravar(conteudo: bytes):
        if conteudo == presa:
            comecou.set()
            assert soltar.wait(30)
        return regravar_logo(conteudo)

    monkeypatch.setattr(logos, "regravar_logo", regravar)
    yield presa, comecou, soltar
    soltar.set()


async def test_uma_empresa_nao_ocupa_o_decodificador_das_outras(
    cliente, dono, decodificador_preso
) -> None:
    presa, comecou, soltar = decodificador_preso
    outra = (await tenant_com_escopo(cliente))["cabecalho"]
    muitos = [asyncio.create_task(_enviar(cliente, dono, presa)) for _ in range(20)]
    assert await asyncio.to_thread(comecou.wait, 10)
    # Uma gera e três esperam: as outras dezesseis são recusadas na hora.
    async with asyncio.timeout(10):
        while sum(tarefa.done() for tarefa in muitos) < 16:
            await asyncio.sleep(0.01)
    recusadas = [tarefa.result() for tarefa in muitos if tarefa.done()]
    for recusada in recusadas:
        assert recusada.status_code == 503, recusada.text
        assert recusada.json()["codigo"] == "LOGO_OCUPADO" and recusada.json()["retryable"] is True
        assert int(recusada.headers["Retry-After"]) > 0

    async with asyncio.timeout(10):
        assert (await _enviar(cliente, outra, _imagem("PNG"))).status_code == 201
    soltar.set()
    codigos = sorted(r.status_code for r in await asyncio.gather(*muitos))
    assert codigos == [200] * 3 + [201] + [503] * 16
    assert (logos._DECODIFICADORES._pedidos, logos._DECODIFICADORES._cotas) == (0, {})


async def _como_empresa(conteudo: bytes, empresa: uuid.UUID):
    with contexto_consumidor.usando(None, empresa):
        return await logos._DECODIFICADORES.rodar(logos.regravar_logo, conteudo)


async def test_teto_do_processo_e_desistencia_so_soltam_a_vaga_no_fim_da_thread(
    decodificador_preso,
) -> None:
    presa, comecou, soltar = decodificador_preso
    vagas = logos._DECODIFICADORES
    empresa = uuid.uuid4()
    gerando = asyncio.create_task(_como_empresa(presa, empresa))
    assert await asyncio.to_thread(comecou.wait, 10)
    na_fila = [asyncio.create_task(_como_empresa(presa, empresa)) for _ in range(3)]
    outras = [asyncio.create_task(_como_empresa(presa, uuid.uuid4())) for _ in range(6)]
    await asyncio.sleep(0.05)
    assert vagas._pedidos == 10
    with pytest.raises(ErroDeCliente) as cheio:
        await _como_empresa(presa, uuid.uuid4())
    assert cheio.value.codigo is CodigoErro.LOGO_OCUPADO

    for tarefa in (gerando, *na_fila, *outras[1:]):
        tarefa.cancel()
    await asyncio.sleep(0.05)
    # Quem esperava saiu; a thread de quem desistiu continua ocupada e contada.
    assert vagas._pedidos == 2 and ("empresa", empresa) in vagas._cotas
    soltar.set()
    assert (await outras[0]).formato == "PNG"
    for tarefa in (gerando, *na_fila, *outras[1:]):
        with pytest.raises(asyncio.CancelledError):
            await tarefa
    async with asyncio.timeout(10):
        while vagas._pedidos:
            await asyncio.sleep(0.01)
    assert vagas._cotas == {}


async def test_vaga_volta_depois_de_erro() -> None:
    for _ in range(12):
        with pytest.raises(LogoRecusada):
            await _como_empresa(b"nao e imagem", uuid.uuid4())
    assert (logos._DECODIFICADORES._pedidos, logos._DECODIFICADORES._cotas) == (0, {})


# --------------------------------------------------------------------------- log e prazo


def test_metadado_da_imagem_nao_vai_para_o_log_em_nivel_nenhum(capsys) -> None:
    exif = Image.Exif()
    exif[0x013B] = "SEGREDO-NO-EXIF"
    info = PngImagePlugin.PngInfo()
    info.add_text("Author", "SEGREDO-NO-PNG")
    raiz = logging.getLogger()
    antes = (raiz.level, list(raiz.handlers))
    try:
        configurar_logging("DEBUG", json_output=True)
        regravar_logo(_imagem("JPEG", exif=exif))
        regravar_logo(_imagem("PNG", pnginfo=info, exif=exif))
        saida = capsys.readouterr().out
    finally:
        raiz.setLevel(antes[0])
        raiz.handlers[:] = antes[1]
    assert "SEGREDO" not in saida and "PIL." not in saida


async def test_leitura_presa_no_banco_desiste_logo_e_o_impresso_sai_sem(
    cliente, sessao_db, dono, caplog
) -> None:
    assert (await _enviar(cliente, dono, _imagem("PNG"))).status_code == 201
    (linha,) = await _linhas(sessao_db)
    tenant_id, imagem = linha.tenant_id, linha.imagem
    xml = f"<a><emit><CNPJ>{CNPJ}</CNPJ></emit></a>"
    prazo = text("select current_setting('statement_timeout')")
    antes = await sessao_db.scalar(prazo)
    assert await logo_do_emitente(sessao_db, tenant_id, xml) == imagem
    assert await sessao_db.scalar(prazo) == antes, "o prazo curto é só da leitura da logo"
    await sessao_db.commit()

    async with sessao_db.bind.connect() as travando:
        await travando.execute(text("lock table logos_emitente in access exclusive mode"))
        with caplog.at_level(logging.WARNING):
            async with asyncio.timeout(10):
                assert await logo_do_emitente(sessao_db, tenant_id, xml) is None
        await travando.rollback()
    assert "logo_do_emitente_indisponivel" in caplog.text
    assert await sessao_db.scalar(prazo) == antes


@pytest.mark.parametrize(("gasto_s", "sobra"), [(1.5, "500"), (9.0, "1")])
async def test_as_duas_consultas_da_leitura_dividem_um_prazo_so(
    cliente, sessao_db, dono, monkeypatch, gasto_s, sobra
) -> None:
    """A segunda consulta só tem o que a primeira deixou; nunca zero, que no PostgreSQL é "sem prazo"."""
    assert (await _enviar(cliente, dono, _imagem("PNG"))).status_code == 201
    (linha,) = await _linhas(sessao_db)
    tenant_id, imagem = linha.tenant_id, linha.imagem
    await sessao_db.commit()
    antes = await sessao_db.scalar(text("select current_setting('statement_timeout')"))
    relogio, prazos, original = iter([100.0, 100.0 + gasto_s]), [], leitura_da_logo._prazo

    async def anotar(db, valor):
        prazos.append(valor)
        await original(db, "2000" if valor == "1" else valor)  # 1 ms de verdade falharia ao acaso

    monkeypatch.setattr(leitura_da_logo, "time", SimpleNamespace(monotonic=lambda: next(relogio)))
    monkeypatch.setattr(leitura_da_logo, "_prazo", anotar)
    xml = f"<a><emit><CNPJ>{CNPJ}</CNPJ></emit></a>"
    assert await logo_do_emitente(sessao_db, tenant_id, xml) == imagem
    assert prazos == ["2000", sobra, antes]


# --------------------------------------------------------------------------- escopo e isolamento


async def _tres(cliente, cab) -> list[int]:
    respostas = (
        await _enviar(cliente, cab, _imagem("PNG")),
        await cliente.get(_rota(), headers=cab),
        await cliente.delete(_rota(), headers=cab),
    )
    return [r.status_code for r in respostas]


async def test_escopos_chave_vencida_e_vinculado(cliente, sessao_db, app_teste) -> None:
    ligar_admin(app_teste)
    consumidor = await criar_consumidor(cliente)
    outro = await criar_consumidor(cliente)
    tenant = await criar_tenant(cliente, consumidor, escopos=["leitura", "emissao"])
    vinculo = await vincular(cliente, tenant, outro, ["leitura", "emissao"])
    assert await _tres(cliente, {}) == [401, 401, 401]
    assert await _tres(cliente, vinculo["cab"]) == [403, 403, 403]
    for escopos, esperado in ((["leitura"], [403, 200, 403]), ([], [403, 403, 403])):
        await sessao_db.execute(
            update(Tenant)
            .where(Tenant.id == uuid.UUID(tenant["id"]))
            .values(api_key_escopos=escopos)
        )
        await sessao_db.commit()
        assert await _tres(cliente, tenant["cab"]) == esperado
    await sessao_db.execute(
        update(Tenant)
        .where(Tenant.id == uuid.UUID(tenant["id"]))
        .values(api_key_escopos=None, api_key_expira_em=datetime.now(UTC) - timedelta(days=1))
    )
    await sessao_db.commit()
    assert await _tres(cliente, tenant["cab"]) == [401, 401, 401]


def _sem_a_hora(pdf: bytes) -> bytes:
    """`/v1/representacoes` não fixa a data do PDF: saem a data e o `/ID` para comparar o resto byte a byte."""
    return re.sub(rb"/(CreationDate|ModDate) \([^)]*\)|/ID\s*\[[^\]]*\]", b"", pdf)


async def _pdf_do_xml(cliente, cab, xml: bytes) -> bytes:
    resposta = await cliente.post(
        "/v1/representacoes", files={"arquivo": ("n.xml", xml, "application/xml")}, headers=cab
    )
    assert resposta.status_code == 200, resposta.text
    return _sem_a_hora(resposta.content)


def _tem_imagem(pdf: bytes) -> bool:
    return any(pagina.images for pagina in PdfReader(BytesIO(pdf)).pages)


async def test_impresso_usa_a_logo_atual_so_do_proprio_tenant(cliente, sessao_db, dono) -> None:
    registrar_todas()
    xml = simples(1)
    emitente = documento_do_emitente(xml)
    sem_logo = _sem_a_hora(base.gerar("nfe", xml, formato="danfe"))
    outra = (await tenant_com_escopo(cliente))["cabecalho"]
    assert await _pdf_do_xml(cliente, dono, xml) == sem_logo

    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "SEGREDO-NO-METADADO")
    primeira = _imagem("PNG", pnginfo=info)
    assert (await _enviar(cliente, dono, primeira, emitente)).status_code == 201
    com_logo = await _pdf_do_xml(cliente, dono, xml)
    assert _tem_imagem(com_logo) and not _tem_imagem(sem_logo)
    assert b"SEGREDO-NO-METADADO" not in com_logo

    # Mesmo documento em outra empresa: não vê, não usa e não apaga.
    assert await _pdf_do_xml(cliente, outra, xml) == sem_logo
    assert (await cliente.get(_rota(emitente), headers=outra)).json() == {"tem_logo": False}
    assert (await cliente.delete(_rota(emitente), headers=outra)).status_code == 204
    assert await _pdf_do_xml(cliente, dono, xml) == com_logo

    # A troca vale na reimpressão; a de outro documento do mesmo tenant não entra.
    assert (await _enviar(cliente, dono, logo_de_exemplo(), emitente)).status_code == 200
    assert await _pdf_do_xml(cliente, dono, xml) not in (com_logo, sem_logo)
    assert (await cliente.delete(_rota(emitente), headers=dono)).status_code == 204
    assert (await _enviar(cliente, dono, primeira, CNPJ_ALFA)).status_code == 201
    assert await _pdf_do_xml(cliente, dono, xml) == sem_logo


async def test_logo_que_nao_abre_nao_impede_o_impresso(cliente, sessao_db, dono, caplog) -> None:
    registrar_todas()
    xml = simples(1)
    emitente = documento_do_emitente(xml)
    assert (await _enviar(cliente, dono, _imagem("PNG"), emitente)).status_code == 201
    await sessao_db.execute(update(LogoEmitente).values(imagem=b"estragada"))
    await sessao_db.commit()
    with caplog.at_level(logging.WARNING):
        assert await _pdf_do_xml(cliente, dono, xml) == _sem_a_hora(
            base.gerar("nfe", xml, formato="danfe")
        )
    assert "logo_do_emitente_ilegivel: LogoRecusada" in caplog.text
    assert emitente not in caplog.text


async def test_falha_ao_ler_o_cadastro_deixa_a_transacao_utilizavel(sessao_db, caplog) -> None:
    with caplog.at_level(logging.WARNING):
        assert await logo_do_emitente(sessao_db, "nao-e-uuid", b"<a/>") is None
    assert "logo_do_emitente_indisponivel" in caplog.text
    assert await sessao_db.scalar(text("select 1")) == 1


@pytest.mark.parametrize(
    "xml",
    [None, "", "<a/>", "<a><emit/></a>", "<a><emit><CNPJ>0</CNPJ></emit></a>", "nao e xml"],
)
async def test_sem_emitente_legivel_nao_ha_logo(cliente, sessao_db, dono, xml) -> None:
    assert (await _enviar(cliente, dono, _imagem("PNG"))).status_code == 201
    (linha,) = await _linhas(sessao_db)
    assert await logo_do_emitente(sessao_db, linha.tenant_id, xml) is None
    achada = f"<a><emit><CNPJ>{CNPJ}</CNPJ></emit></a>"
    assert await logo_do_emitente(sessao_db, linha.tenant_id, achada) == linha.imagem
    assert await logo_do_emitente(sessao_db, uuid.uuid4(), achada) is None


def test_o_objeto_nao_leva_documento_nem_imagem_para_o_log() -> None:
    linha = LogoEmitente(documento=CPF, imagem=b"imagem")
    assert CPF not in repr(linha) and "imagem" not in repr(linha)


async def test_cada_emitente_do_tenant_recebe_a_propria_logo(cliente, sessao_db, dono) -> None:
    for documento, tamanho in ((CNPJ, (40, 30)), (CNPJ_ALFA, (30, 40)), (CPF, (20, 20))):
        assert (await _enviar(cliente, dono, _imagem("PNG", tamanho), documento)).status_code == 201
    linhas = {linha.documento: linha for linha in await _linhas(sessao_db)}
    for documento, linha in linhas.items():
        xml = f"<a><emit><CNPJ>{documento}</CNPJ></emit></a>"
        assert await logo_do_emitente(sessao_db, linha.tenant_id, xml) == linha.imagem


@pytest.mark.parametrize("representacao", sorted(XML_POR_REPRESENTACAO))
def test_o_emitente_e_achado_em_todos_os_leiautes(representacao) -> None:
    documento = documento_do_emitente(XML_POR_REPRESENTACAO[representacao]())
    assert documento is not None and len(documento) in (11, 14)


# --------------------------------------------------------------------------- inventário


def _do_corpo(no: ast.AST):
    """O que a função executa: sem o decorador e sem as funções de dentro, que são conferidas à parte."""
    yield no
    if not isinstance(no, ast.AsyncFunctionDef | ast.FunctionDef):
        for filho in ast.iter_child_nodes(no):
            yield from _do_corpo(filho)


def _sem_logo(codigo: str) -> list[str]:
    """Funções que entregam `application/pdf` sem passar adiante a logo lida pelo tenant e pelo XML.

    O que marca o caminho é o tipo entregue (no corpo, e não no decorador), e não o nome de quem gera o PDF.
    """
    faltam = []
    for funcao in ast.walk(ast.parse(codigo)):
        if not isinstance(funcao, ast.AsyncFunctionDef | ast.FunctionDef):
            continue
        nos = [no for instrucao in funcao.body for no in _do_corpo(instrucao)]
        entrega = any(isinstance(n, ast.Constant) and n.value == "application/pdf" for n in nos)
        logos_passadas = [
            ast.unparse(n.value) for n in nos if isinstance(n, ast.keyword) and n.arg == "logo"
        ]
        # Quem recebe a logo por parâmetro tem de repassá-la.
        repassa = any(a.arg == "logo" for a in funcao.args.kwonlyargs + funcao.args.args)
        usa = "logo" in logos_passadas or any(ast.unparse(n) == "com_logo(logo)" for n in nos)
        if (
            entrega and not any(v.startswith("await logo_do_emitente(") for v in logos_passadas)
        ) or (repassa and not usa):
            faltam.append(funcao.name)
    return faltam


@pytest.mark.parametrize(
    "corpo",
    [
        "    return Response(await desenhar(x), media_type='application/pdf')",
        "    return com_sha(await outro(x, logo=None), 'application/pdf')",
        "    pdf = await outro(x, logo=b'')\n    return Response(pdf, media_type='application/pdf')",
    ],
)
def test_inventario_enxerga_o_caminho_sem_logo(corpo) -> None:
    assert _sem_logo(f"async def rota(x):\n{corpo}") == ["rota"]
    assert _sem_logo("async def meio(x, *, logo):\n    return await outro(x)") == ["meio"]


def test_todo_caminho_que_entrega_pdf_carrega_a_logo() -> None:
    faltam = {
        arquivo.relative_to(APP).as_posix(): funcoes
        for arquivo in APP.rglob("*.py")
        # `app/danfe` desenha com a logo do contexto (`app.danfe.logo.com_logo`): não lê cadastro.
        if arquivo.relative_to(APP).parts[0] != "danfe"
        and (funcoes := _sem_logo(arquivo.read_text(encoding="utf-8")))
    }
    assert faltam == {}


# --------------------------------------------------------------------------- a credencial cai durante a decodificação


async def _cortar(dono: dict[str, str], o_que: str) -> None:
    async with obter_sessionmaker()() as sessao:
        if o_que == "acesso revogado":
            tenant = await sessao.scalar(select(Tenant).where(Tenant.api_key_hash == _hash(dono)))
            assert tenant is not None
            await consumidores.revogar_acesso(
                sessao, tenant.id, ator="operador", encerrar_vinculos=False
            )
        else:
            valores = {
                "só leitura": {"api_key_escopos": ["leitura"]},
                "vencida": {"api_key_expira_em": datetime.now(UTC) - timedelta(seconds=1)},
            }[o_que]
            await sessao.execute(
                update(Tenant).where(Tenant.api_key_hash == _hash(dono)).values(**valores)
            )
        await sessao.commit()


def _hash(cab: dict[str, str]) -> str:
    return hash_api_key(cab["X-API-Key"])


@pytest.mark.parametrize(
    ("o_que", "status"), [("acesso revogado", 401), ("vencida", 401), ("só leitura", 403)]
)
async def test_credencial_que_cai_na_decodificacao_nao_troca_a_logo(
    cliente, sessao_db, dono, monkeypatch, o_que, status
) -> None:
    primeira = _imagem("PNG")
    assert (await _enviar(cliente, dono, primeira)).status_code == 201
    original = logos._DECODIFICADORES.rodar

    async def decodificar_e_cortar(*args, **nomeados):
        feito = await original(*args, **nomeados)
        await _cortar(dono, o_que)
        return feito

    monkeypatch.setattr(logos._DECODIFICADORES, "rodar", decodificar_e_cortar)
    resposta = await _enviar(cliente, dono, _imagem("JPEG"))
    assert resposta.status_code == status, resposta.text
    (linha,) = await _linhas(sessao_db)
    assert linha.sha256 == hashlib.sha256(primeira).hexdigest()
    gravacoes = select(func.count()).where(AuditoriaEvento.acao.like("logo_emitente.%"))
    assert await sessao_db.scalar(gravacoes) == 1


@pytest.mark.parametrize(
    ("o_que", "status"), [("acesso revogado", 401), ("vencida", 401), ("só leitura", 403)]
)
async def test_credencial_que_cai_depois_da_entrada_nao_apaga_a_logo(
    cliente, sessao_db, dono, monkeypatch, o_que, status
) -> None:
    assert (await _enviar(cliente, dono, _imagem("PNG"))).status_code == 201
    original = deps.marcar_consumidor

    async def entrar_e_cortar(*args, **nomeados):
        await original(*args, **nomeados)
        await _cortar(dono, o_que)

    monkeypatch.setattr(deps, "marcar_consumidor", entrar_e_cortar)
    resposta = await cliente.delete(_rota(), headers=dono)
    assert resposta.status_code == status, resposta.text
    assert len(await _linhas(sessao_db)) == 1
    apagadas = select(func.count()).where(AuditoriaEvento.acao == "logo_emitente.apagar")
    assert await sessao_db.scalar(apagadas) == 0


async def test_chave_adicional_nao_administra_a_logo(cliente, dono) -> None:
    """A logo fica sob `/v1/me`, que é só da chave principal."""
    async with obter_sessionmaker()() as sessao:
        tenant = await sessao.scalar(select(Tenant).where(Tenant.api_key_hash == _hash(dono)))
        assert tenant is not None
        _, valor = await chaves.criar(
            sessao,
            tenant.id,
            nome="loja",
            escopos=["leitura", "emissao"],
            expira_em=None,
            ator="teste",
        )
        await sessao.commit()
    adicional = {"X-API-Key": valor}
    assert (await _enviar(cliente, adicional, _imagem("PNG"))).status_code == 403
    assert (await cliente.get(_rota(), headers=adicional)).status_code == 403
