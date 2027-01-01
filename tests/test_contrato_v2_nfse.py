"""Contrato v2 da NFS-e nacional (ONB-120 a 123): emissão, reconsulta, XML, DANFSe e eventos, com PostgreSQL real.

A SEFIN é falsa e conta cada chamada; nada fica travado no banco enquanto ela responde (vigia estrito).
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import uuid
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import pytest
from app.api.v1 import nfe_emissao
from app.api.v2 import nfse as rota_nfse
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.municipio import MunicipioNFSe
from app.db.models.tenant import Tenant, TenantCertificate, TenantFiscalConfig
from app.db.session import obter_engine, obter_sessionmaker
from app.nfse.adapter import RespostaEvento, SefinMockAdapter
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import event, select, text, update
from sqlalchemy.util import await_only

from tests.apoio_evento_nfse import MOTIVOS_SEM_PROVA, evento_do_pedido, evento_xml, sem_prova
from tests.contrato_v2_transportes_comum import contar, gravar, linha, referencia
from tests.impressos_comum import ler_paginas, marcas
from tests.nfe_comum import tenant_com_escopo
from tests.test_integracoes import cabecalho, pronto

__all__ = ["pronto"]

BASE = "/v2/nfse-nacional/documentos"
CANCELAR = {"c_motivo": "1", "x_motivo": "Servico nao foi prestado ao tomador"}
EMITIR = SefinMockAdapter.emitir
#: Travas que outras conexões esperam desta.
ESPERANDO_POR_ESTA = "SELECT count(*) FROM pg_locks WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture
async def tenant(cliente) -> dict[str, Any]:
    """O tenant de `pronto`, com chave de escopo declarado: o v2 não emite com chave sem escopo (ONB-074)."""
    dados = await tenant_com_escopo(cliente)
    return {**dados["tenant"], "api_key": dados["cabecalho"]["X-API-Key"]}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


class Sefin:
    """SEFIN falsa com memória entre requisições: DPS vira nota, evento registrado fica consultável."""

    def __init__(self) -> None:
        self.real = SefinMockAdapter()
        self.chamadas: Counter[str] = Counter()
        self.processa = True
        self.erro: ErroSefin | None = None
        self.erro_da_consulta: ErroSefin | None = None
        self.erro_do_evento: ErroSefin | None = None
        self.erro_da_consulta_do_evento: ErroSefin | None = None
        self.eventos: dict[tuple[str, str, int], bytes] = {}
        self.espera: threading.Event | None = None
        self.marca = ""
        self.devolve: Callable[[bytes], bytes] | None = None

    def emitir(self, dps: bytes) -> Any:
        self.chamadas["emitir"] += 1
        if self.espera is not None:
            assert self.espera.wait(30)
        recebida = EMITIR(self.real, dps) if self.processa else None
        if self.erro is not None:
            raise self.erro
        return recebida

    def consultar_dps(self, id_dps: str) -> str | None:
        self.chamadas["consultar_dps"] += 1
        if self.erro_da_consulta is not None:
            raise self.erro_da_consulta
        return self.real._por_dps.get(id_dps)

    def consultar_nfse(self, chave: str) -> Any:
        return self.real._emitidas[chave]

    def registrar_evento(self, chave: str, pedido: bytes, **_: Any) -> RespostaEvento:
        self.chamadas["evento"] += 1
        if self.espera is not None:
            assert self.espera.wait(30)
        codigo = evento_do_pedido(pedido)[0]
        sequencia = sum(c[:2] == (chave, codigo) for c in self.eventos) + 1
        _, xml = evento_do_pedido(pedido, sequencia, extra=self.marca)
        if self.processa:
            self.eventos[(chave, codigo, sequencia)] = xml
        if self.devolve is not None:
            xml = self.devolve(xml)
            if self.processa:
                self.eventos[(chave, codigo, sequencia)] = xml
        if self.erro_do_evento is not None:
            raise self.erro_do_evento
        return RespostaEvento(evento_xml=xml, data_processamento="2026-12-01T12:01:00-03:00")

    def consultar_evento(self, chave: str, tipo: str, n_seq: int = 1) -> bytes | None:
        self.chamadas["consultar_evento"] += 1
        if self.erro_da_consulta_do_evento is not None:
            raise self.erro_da_consulta_do_evento
        return self.eventos.get((chave, tipo, n_seq))


@pytest.fixture
def sefin(monkeypatch) -> Sefin:
    duble = Sefin()
    for nome in (
        "emitir",
        "consultar_dps",
        "consultar_nfse",
        "registrar_evento",
        "consultar_evento",
    ):
        monkeypatch.setattr(
            SefinMockAdapter,
            nome,
            lambda _s, *a, _n=nome, **k: getattr(duble, _n)(*a, **k),
        )
    return duble


def _rejeicao() -> ErroSefin:
    return ErroSefin(
        TipoErroFiscal.REJEICAO, "a SEFIN recusou", [MensagemSefin("E0120", "IM não cadastrada")]
    )


def _ambiguo() -> ErroSefin:
    return ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu antes da resposta")


def _indisponivel() -> ErroSefin:
    return ErroSefin(TipoErroFiscal.INDISPONIVEL, "fora do ar antes do envio")


def pedido(**extra: Any) -> dict[str, Any]:
    return {
        "referencia": referencia(),
        "ambiente": "homologacao",
        "calculo": {
            "id": str(uuid.uuid4()),
            "motor": "fiscal-engine:v1",
            "arredondamento": "nbr5891-half-even-v1",
        },
        "valor": "150.50",
        "descricao": "Corte e barba",
        "tomador_nome": "Ana Silva",
        "tomador_documento": "11144477735",
        **extra,
    }


async def emitir(cliente, quem, corpo: dict[str, Any]):
    return await cliente.post(
        BASE, json=corpo, headers={**cabecalho(quem), "Idempotency-Key": corpo["referencia"]}
    )


async def autorizada(cliente, quem, **extra: Any) -> dict[str, Any]:
    resposta = await emitir(cliente, quem, pedido(**extra))
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado", resposta.text
    return resposta.json()


async def ler(cliente, quem, sufixo: str, metodo: str = "get", **kw: Any):
    return await getattr(cliente, metodo)(f"{BASE}/{sufixo}", headers=cabecalho(quem), **kw)


async def pedir(cliente, quem, ref: str, tipo: str, dados: dict, idem: str = "evento-0001"):
    corpo = {"tipo": tipo, "idempotencia": idem, "dados": dados}
    return await ler(cliente, quem, f"{ref}/eventos", "post", json=corpo)


async def _envelhecer() -> None:
    async with obter_sessionmaker()() as sessao:
        for comando in (
            "UPDATE invoice_events SET created_at = created_at - interval '11 minutes'",
            "UPDATE invoices SET updated_at = updated_at - interval '11 minutes'",
            "UPDATE eventos_v2 SET created_at = created_at - interval '11 minutes'",
        ):
            await sessao.execute(text(comando))
        await sessao.commit()


async def test_onb_020_031_032_emite_com_prova_xml_e_danfse(cliente, pronto, sefin) -> None:
    """ONB-003/020/031/032/050/051: chave de 50, número, `dhProc` e `tpAmb`; XML e DANFSe com hash."""
    corpo = pedido()
    resposta = await emitir(cliente, pronto, corpo)
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert (doc["estado"], doc["modelo"], doc["autoridade"]) == (
        "autorizado",
        "nfse-nacional",
        "sefin_nacional",
    )
    prova = doc["prova"]
    assert len(doc["chave"]) == 50 and prova["chave"] == doc["chave"]
    assert prova["tpAmb"] == "2" and prova["dhProc"] and int(prova["nNFSe"]) == doc["numero"]
    assert prova["nProt"] is None and doc["calculo"] == corpo["calculo"]
    ref = corpo["referencia"]
    assert (await ler(cliente, pronto, ref)).json() == doc

    xml = await ler(cliente, pronto, f"{ref}/xml")
    assert xml.headers["x-sha256"] == hashlib.sha256(xml.content).hexdigest()
    assert doc["chave"].encode() in xml.content
    pdf = await ler(cliente, pronto, f"{ref}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


async def test_onb_021_repeticao_conflito_e_simultaneas(cliente, pronto, sefin) -> None:
    """ONB-021/121: uma nota, um envio; a simultânea vê `processando`; outro corpo é 409."""
    corpo = pedido()
    sefin.espera = threading.Event()
    primeira = asyncio.create_task(emitir(cliente, pronto, corpo))
    for _ in range(500):
        if sefin.chamadas["emitir"]:
            break
        await asyncio.sleep(0.01)
    segunda = await emitir(cliente, pronto, corpo)
    reconsulta = await ler(cliente, pronto, f"{corpo['referencia']}/reconsultar", "post")
    sefin.espera.set()
    resposta = await primeira
    assert (segunda.status_code, segunda.json()["estado"]) == (200, "processando"), segunda.text
    assert reconsulta.json()["estado"] == "processando"  # em voo: "não consta" não prova nada
    assert resposta.status_code == 201 and resposta.json()["estado"] == "autorizado", resposta.text

    repetida = await emitir(cliente, pronto, corpo)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    outro = await emitir(cliente, pronto, {**corpo, "valor": "999.00"})
    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert sefin.chamadas["emitir"] == 1 and await contar(Invoice) == 1
    divergente = await cliente.post(
        BASE, json=corpo, headers={**cabecalho(pronto), "Idempotency-Key": referencia()}
    )
    assert divergente.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"


async def test_onb_033_121_rejeicao_e_estado_e_aceita_substituta(cliente, pronto, sefin) -> None:
    sefin.erro, sefin.processa = _rejeicao(), False
    corpo = pedido()
    resposta = await emitir(cliente, pronto, corpo)
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert doc["estado"] == "rejeitado"
    assert doc["rejeicao"] == {"cStat": "E0120", "xMotivo": "IM não cadastrada"}
    # A data da recusa vem no v2 e no v1, e é ela que põe a recusada no mês da contagem.
    recusada_em = datetime.fromisoformat(doc["recusada_em"])
    na_v1 = (await cliente.get("/v1/emissoes", headers=cabecalho(pronto))).json()
    assert [datetime.fromisoformat(n["recusada_em"]) for n in na_v1] == [recusada_em]
    uso = await cliente.get("/v1/me/uso/documentos", headers=cabecalho(pronto))
    assert [(i["modelo"], i["ambiente"], i["estado"], i["total"]) for i in uso.json()["itens"]] == [
        ("nfse", "homologacao", "rejeitada", 1)
    ]
    assert (await ler(cliente, pronto, f"{corpo['referencia']}/xml")).status_code == 409
    assert (await ler(cliente, pronto, f"{corpo['referencia']}/pdf")).status_code == 409

    sefin.erro, sefin.processa = None, True
    nova = pedido(substitui_referencia=corpo["referencia"])
    emitida = await emitir(cliente, pronto, nova)
    assert emitida.status_code == 201 and emitida.json()["estado"] == "autorizado", emitida.text
    for anterior in (corpo["referencia"], nova["referencia"], referencia()):
        negada = await emitir(cliente, pronto, pedido(substitui_referencia=anterior))
        assert negada.json()["codigo"] in ("TENTATIVA_ANTERIOR_NAO_FINAL", "PEDIDO_INVALIDO")


async def test_onb_030_timeout_incerto_e_a_reconsulta_acha_a_nota(cliente, pronto, sefin) -> None:
    sefin.erro, sefin.erro_da_consulta = _ambiguo(), _ambiguo()
    corpo = pedido()
    caiu = await emitir(cliente, pronto, corpo)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    ref = corpo["referencia"]
    assert (await ler(cliente, pronto, ref)).json()["estado"] == "situacao_incerta"
    sem = await ler(cliente, pronto, f"{ref}/reconsultar", "post")
    assert sem.json()["estado"] == "situacao_incerta"  # consulta inconclusiva não decide

    sefin.erro_da_consulta = None
    com = await ler(cliente, pronto, f"{ref}/reconsultar", "post")
    assert com.status_code == 200 and com.json()["estado"] == "autorizado", com.text
    assert com.json()["prova"]["nNFSe"] and sefin.chamadas["emitir"] == 1
    consultas = sefin.chamadas["consultar_dps"]
    await ler(cliente, pronto, f"{ref}/reconsultar", "post")
    assert sefin.chamadas["consultar_dps"] == consultas


async def test_onb_021_nao_consta_encerra_so_depois_da_janela(cliente, pronto, sefin) -> None:
    """A SEFIN não tem a DPS: enquanto o envio pode estar vivo, incerto; depois, `erro_envio` e substituível."""
    sefin.erro, sefin.processa = _ambiguo(), False
    corpo = pedido()
    ref = corpo["referencia"]
    assert (await emitir(cliente, pronto, corpo)).status_code == 504
    cedo = await ler(cliente, pronto, f"{ref}/reconsultar", "post")
    assert cedo.json()["estado"] == "situacao_incerta"
    await _envelhecer()
    depois = await ler(cliente, pronto, f"{ref}/reconsultar", "post")
    assert depois.json()["estado"] == "erro_envio", depois.text
    assert "não tem nota" in depois.json()["rejeicao"]["xMotivo"]
    sefin.erro, sefin.processa = None, True
    await autorizada(cliente, pronto, substitui_referencia=ref)


async def test_erro_antes_do_envio_e_erro_envio(cliente, pronto, sefin) -> None:
    sefin.erro, sefin.processa = _indisponivel(), False
    corpo = pedido()
    resposta = await emitir(cliente, pronto, corpo)
    assert resposta.status_code == 504 and resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert resposta.json()["pode_ter_sido_processada"] is False
    assert (await ler(cliente, pronto, corpo["referencia"])).json()["estado"] == "erro_envio"


async def test_circuito_aberto_nao_deixa_rastro(cliente, pronto, sefin, monkeypatch) -> None:
    from app.api.v1 import emissoes

    async def aberto(*_a: Any, **_k: Any) -> None:
        raise CircuitoAberto(30)

    monkeypatch.setattr(emissoes, "emitir_com_circuito", aberto)
    corpo = pedido()
    resposta = await emitir(cliente, pronto, corpo)
    assert resposta.status_code == 504 and "nada foi enviado" in resposta.text
    assert await contar(DocumentoV2) == 0 and await contar(Invoice) == 0


async def test_recusa_local_devolve_a_referencia(cliente, pronto, sefin, sessao_db) -> None:
    """Configuração ausente, cIndOp inválido e certificado ausente: nada gravado, a mesma referência serve depois."""
    corpo = pedido(municipio_ibge="5208707")
    sem = await emitir(cliente, pronto, corpo)
    assert sem.status_code == 422 and sem.json()["codigo"] == "PEDIDO_INVALIDO", sem.text
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            extra={"c_nbs": "101011100", "c_ind_op": "999999", "c_class_trib": "000001"}
        )
    )
    await sessao_db.commit()
    corpo = pedido()
    cindop = await emitir(cliente, pronto, corpo)
    assert cindop.status_code == 422 and cindop.json()["codigo"] == "NFSE_CINDOP_INVALIDO"
    await sessao_db.execute(update(TenantFiscalConfig).values(extra={}))
    await sessao_db.execute(update(TenantCertificate).values(ativo=False))
    await sessao_db.commit()
    cert = await emitir(cliente, pronto, corpo)
    assert cert.status_code == 422 and cert.json()["codigo"] == "CERTIFICADO_AUSENTE", cert.text
    assert "certificado" in cert.text
    assert await contar(DocumentoV2) == 0 and await contar(Invoice) == 0
    await sessao_db.execute(update(TenantCertificate).values(ativo=True))
    await sessao_db.commit()
    assert (await emitir(cliente, pronto, corpo)).status_code == 201


async def test_municipio_de_rota_municipal_e_recusado_antes_de_tudo(
    cliente, pronto, sefin, sessao_db
) -> None:
    await sessao_db.execute(
        text(
            "UPDATE tenant_fiscal_configs SET aderente_emissor_nacional = false, simples_nacional = false, "
            "aderente_confirmado_em = now()"
        )
    )
    sessao_db.add(
        MunicipioNFSe(
            codigo_ibge=await sessao_db.scalar(select(TenantFiscalConfig.municipio_ibge)),
            nome="Municipio de Teste",
            uf="GO",
            provedor="abrasf_2_04",
            url_homologacao="https://prefeitura.example/ws",
            fonte_url="https://prefeitura.example/manual",
        )
    )
    await sessao_db.commit()
    resposta = await emitir(cliente, pronto, pedido())
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "MUNICIPIO_NAO_ADERENTE"
    assert "/v2/nfse-municipal/documentos" in resposta.text and await contar(Invoice) == 0


async def test_cota_depois_da_repeticao(cliente, pronto, sefin, app_teste) -> None:
    cota = EmissaoCota.padrao(limite=1)
    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota
    corpo = pedido()
    assert (await emitir(cliente, pronto, corpo)).status_code == 201
    assert (await emitir(cliente, pronto, pedido())).json()["codigo"] == "COTA_EXCEDIDA"
    assert (await emitir(cliente, pronto, corpo)).status_code == 200


async def test_onb_070_simulacao_usa_o_duble_mesmo_com_a_sefin_real_configurada(
    cliente, pronto, app_teste, monkeypatch
) -> None:
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="nacional", simulacao_fiscal_habilitada=True
    )
    doc = await autorizada(cliente, pronto, ambiente="simulacao")
    assert doc["autoridade"] == "simulador" and doc["ambiente"] == "simulacao"


async def test_onb_074_106_producao_travada(cliente, pronto, sefin, sessao_db) -> None:
    corpo = pedido(ambiente="producao")
    sem = await emitir(cliente, pronto, corpo)
    assert sem.status_code == 403 and sem.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    await sessao_db.execute(
        update(Tenant).values(
            producao_modelos=["nfse-nacional"], api_key_escopos=["leitura", "emissao", "producao"]
        )
    )
    await sessao_db.commit()
    assert (await emitir(cliente, pronto, corpo)).json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    assert sefin.chamadas["emitir"] == 0


@pytest.mark.parametrize(
    "troca",
    [
        ("<dhProc>", "<dhOutro>", "</dhProc>", "</dhOutro>"),
        ("<tpAmb>2</tpAmb>", "<tpAmb>1</tpAmb>", "", ""),
        ('Id="NFS', 'Id="XXX', "", ""),
        ("<nNFSe>", "<nNFSe>X", "", ""),
        ('versao="1.0', 'versao="9.0', "", ""),
        # ONB-031: a inscrição na chave (posições 10 a 23) é a de outro CNPJ.
        ("211222333000181", "211444777000161", "", ""),
        # E a de outra filial da mesma empresa.
        ("211222333000181", "211222333000262", "", ""),
        ("<cStat>100</cStat>", "<cStat>101</cStat>", "", ""),
        ("<cStat>100</cStat>", "", "", ""),
    ],
)
async def test_onb_031_prova_incompleta_e_incerta(troca, cliente, pronto, sefin, sessao_db) -> None:
    """Sem `dhProc`, `tpAmb`, chave ou número da NFS-e, ou em leiaute desconhecido: nunca `autorizado`."""
    doc = await autorizada(cliente, pronto)
    xml = (await linha(FiscalDocument)).xml_autorizado
    novo = xml.replace(troca[0], troca[1], 1).replace(troca[2] or "\0", troca[3], 1)
    assert novo != xml
    await sessao_db.execute(update(FiscalDocument).values(xml_autorizado=novo))
    await sessao_db.commit()
    lido = (await ler(cliente, pronto, doc["referencia"])).json()
    assert lido["estado"] == "situacao_incerta", lido


@pytest.mark.parametrize("cstat", ["100", "102", "103", "107"])
async def test_onb_031_toda_situacao_do_tstat_e_de_nota_gerada(
    cstat, cliente, pronto, sefin, sessao_db
) -> None:
    """O XSD enumera as situações da NFS-e gerada (`TStat`); o conjunto aceito é exatamente o dele."""
    from app.contrato_v2.prova import CSTAT_NFSE_GERADA
    from lxml import etree

    for versao in ("1.01", "1.02"):
        caminho = f"src/notasbr/schemas/nfse-{versao}/tiposSimples_v{versao}.xsd"
        tipo = etree.parse(caminho).find(".//{*}simpleType[@name='TStat']")
        assert {no.get("value") for no in tipo.iter("{*}enumeration")} == CSTAT_NFSE_GERADA
    doc = await autorizada(cliente, pronto)
    xml = (await linha(FiscalDocument)).xml_autorizado.replace(">100<", f">{cstat}<", 1)
    await sessao_db.execute(update(FiscalDocument).values(xml_autorizado=xml))
    await sessao_db.commit()
    assert (await ler(cliente, pronto, doc["referencia"])).json()["estado"] == "autorizado"


# ---------------------------------------------------------------------------- eventos


async def test_onb_040_122_cancelamento_com_xml_por_rota(cliente, pronto, sefin) -> None:
    """ONB-040/052/122: registrado com prova, XML do evento por rota, nota cancelada, sem reenviar na repetição."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    feito = await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    assert feito.status_code == 201, feito.text
    corpo = feito.json()
    assert (corpo["estado"], corpo["sequencia"]) == ("registrado", 1)
    prova = corpo["prova_evento"]
    assert (prova["tpEvento"], prova["chave"], prova["tpAmb"]) == ("101101", doc["chave"], "2")
    assert prova["dhRegEvento"]
    repetido = await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    assert repetido.status_code == 200 and repetido.json() == {**corpo, "ja_existia": True}
    conflito = await pedir(cliente, pronto, ref, "cancelamento", {**CANCELAR, "c_motivo": "2"})
    assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert (await ler(cliente, pronto, ref)).json()["estado"] == "cancelado"
    xml = await ler(cliente, pronto, f"{ref}/eventos/cancelamento/1/xml")
    assert xml.status_code == 200 and b"e101101" in xml.content
    assert (await ler(cliente, pronto, f"{ref}/eventos/cancelamento/2/xml")).status_code == 409
    assert (await ler(cliente, pronto, f"{ref}/eventos/nada/1/xml")).status_code == 409
    lista = (await ler(cliente, pronto, f"{ref}/eventos")).json()
    assert [e["idempotencia"] for e in lista] == ["evento-0001"]
    depois = await pedir(cliente, pronto, ref, "cancelamento", CANCELAR, idem="evento-0002")
    assert depois.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert sefin.chamadas["evento"] == 1


def _marcas(pdf: bytes) -> set[str]:
    return {m.texto for pagina in ler_paginas(pdf) for m in marcas(pagina)}


async def test_onb_051_danfse_acompanha_o_cancelamento(cliente, pronto, sefin) -> None:
    """Válida sem marca; pedido sem resposta, a confirmar; evento provado, cancelada. O `ETag` antigo não vale mais."""
    ref = (await autorizada(cliente, pronto))["referencia"]
    vistos = []
    etag = ""

    async def imprimir() -> None:
        nonlocal etag
        pdf = await cliente.get(
            f"{BASE}/{ref}/pdf", headers={**cabecalho(pronto), "If-None-Match": etag}
        )
        assert pdf.status_code == 200, pdf.text
        etag = pdf.headers["ETag"]
        vistos.append(_marcas(pdf.content))

    await imprimir()
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    assert (await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)).status_code == 504
    await imprimir()
    sefin.erro_da_consulta_do_evento = None
    assert (await ler(cliente, pronto, f"{ref}/reconsultar", "post")).json()[
        "estado"
    ] == "cancelado"
    await imprimir()
    assert vistos == [set(), {"SITUAÇÃO A CONFIRMAR"}, {"CANCELADA"}]


async def test_onb_041_manifestacao_do_prestador(cliente, pronto, sefin) -> None:
    doc = await autorizada(cliente, pronto)
    feito = await pedir(cliente, pronto, doc["referencia"], "confirmacao_prestador", {})
    assert feito.status_code == 201, feito.text
    assert feito.json()["prova_evento"]["tpEvento"] == "202201"
    assert (await ler(cliente, pronto, doc["referencia"])).json()["estado"] == "autorizado"


async def test_onb_040_recusas_locais_nao_prendem_a_idempotencia(cliente, pronto, sefin) -> None:
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    casos = (
        ("cancelamento", {"c_motivo": "7", "x_motivo": "motivo que o leiaute nao tem"}, 422),
        ("cancelamento", {"c_motivo": "1", "x_motivo": "curto"}, 422),
        ("cancelamento", {**CANCELAR, "outro": "1"}, 422),
        ("rejeicao_prestador", {"cMotivo": "999"}, 422),
        ("carta_correcao", {}, 422),
        ("cancelamento_substituicao", {}, 409),
    )
    for tipo, dados, status in casos:
        resposta = await pedir(cliente, pronto, ref, tipo, dados)
        assert resposta.status_code == status, (tipo, resposta.text)
    assert await contar(EventoV2) == 0 and sefin.chamadas["evento"] == 0


async def test_onb_040_certificado_ausente_no_evento(cliente, pronto, sefin, sessao_db) -> None:
    doc = await autorizada(cliente, pronto)
    await sessao_db.execute(update(TenantCertificate).values(ativo=False))
    await sessao_db.commit()
    resposta = await pedir(cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
    assert await contar(EventoV2) == 0


async def test_onb_040_certificado_retirado_no_meio_do_pedido_desfaz_o_evento(
    cliente, pronto, sefin, sessao_db, monkeypatch
) -> None:
    """O A1 sai entre a conferência e a assinatura: nada foi enviado, e a mesma `idempotencia` serve depois."""
    doc = await autorizada(cliente, pronto)
    conferir = rota_nfse._exigir_certificado

    async def conferir_e_retirar(db, tenant) -> None:
        await conferir(db, tenant)
        await sessao_db.execute(update(TenantCertificate).values(ativo=False))
        await sessao_db.commit()

    monkeypatch.setattr(rota_nfse, "_exigir_certificado", conferir_e_retirar)
    recusado = await pedir(cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)
    assert 400 <= recusado.status_code < 500, recusado.text
    assert "certificado" in recusado.text
    assert await contar(EventoV2) == 0 and sefin.chamadas["evento"] == 0

    monkeypatch.undo()
    await sessao_db.execute(update(TenantCertificate).values(ativo=True))
    await sessao_db.commit()
    feito = await pedir(cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)
    assert feito.status_code == 201 and feito.json()["estado"] == "registrado", feito.text


async def test_onb_040_evento_rejeitado(cliente, pronto, sefin) -> None:
    doc = await autorizada(cliente, pronto)
    sefin.erro_do_evento, sefin.processa = _rejeicao(), False
    feito = await pedir(cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)
    assert feito.status_code == 201 and feito.json()["estado"] == "rejeitado", feito.text
    assert feito.json()["rejeicao"]["cStat"] == "E0120"
    assert (await ler(cliente, pronto, doc["referencia"])).json()["estado"] == "autorizado"
    sefin.erro_do_evento = _indisponivel()
    fora = await pedir(
        cliente, pronto, doc["referencia"], "cancelamento", CANCELAR, idem="evento-02"
    )
    assert fora.json()["rejeicao"]["cStat"] is None and fora.json()["rejeicao"]["xMotivo"]


@contextmanager
def _parado_ao_ler_o_pedido(parar: Callable[[], bool], solto: asyncio.Event):
    """A recusa local parada logo depois de ler o pedido de evento, antes de esperar as travas: devolve o sinal da leitura."""
    leu = asyncio.Event()

    def na_leitura(conn, cursor, statement, parameters, context, executemany) -> None:
        if parar() and not leu.is_set() and "FROM eventos_v2" in statement:
            leu.set()
            await_only(asyncio.wait_for(solto.wait(), 30))

    motor = obter_engine().sync_engine
    event.listen(motor, "after_cursor_execute", na_leitura)
    try:
        yield leu
    finally:
        event.remove(motor, "after_cursor_execute", na_leitura)


async def test_a_recusa_nao_apaga_o_cancelamento_que_a_reconsulta_registrou(
    cliente, pronto, sefin, monkeypatch
) -> None:
    """A v1 cancela a nota antes de este pedido sair, e a reconsulta do evento o fecha com essa prova enquanto a recusa
    local espera as travas."""
    from app.api.v1 import emissoes

    ref = (await autorizada(cliente, pronto))["referencia"]
    fatura = await linha(Invoice)
    executar, recusou, solto = emissoes.executar_com_circuito, [], asyncio.Event()

    async def depois_da_v1(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(emissoes, "executar_com_circuito", executar)
        v1 = await cliente.post(
            f"/v1/emissoes/{fatura.id}/cancelamento", json=CANCELAR, headers=cabecalho(pronto)
        )
        assert v1.status_code == 200, v1.text
        recusou.append(asyncio.current_task())
        raise CircuitoAberto(30)

    monkeypatch.setattr(emissoes, "executar_com_circuito", depois_da_v1)
    with _parado_ao_ler_o_pedido(lambda: asyncio.current_task() in recusou, solto) as leu:
        pedindo = asyncio.create_task(pedir(cliente, pronto, ref, "cancelamento", CANCELAR))
        await asyncio.wait_for(leu.wait(), 30)
        feito = await ler(cliente, pronto, f"{ref}/eventos/evento-0001/reconsultar", "post")
        solto.set()
        recusado = await asyncio.wait_for(pedindo, 30)
    assert feito.json()["estado"] == "registrado", feito.text
    assert recusado.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", recusado.text
    repetido = await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    assert (repetido.status_code, repetido.json()["estado"]) == (200, "registrado"), repetido.text
    assert (await ler(cliente, pronto, ref)).json()["estado"] == "cancelado"
    assert sefin.chamadas["evento"] == 1


async def test_a_reconsulta_da_nota_nao_responde_pelo_evento_desfeito(
    cliente, pronto, sefin, monkeypatch
) -> None:
    """O pedido some, desfeito, entre a leitura dos pendentes e a consulta do evento: a nota existe, e segue autorizada."""
    from app.api.v1 import emissoes
    from app.api.v2 import nfse

    ref = (await autorizada(cliente, pronto))["referencia"]
    reconsultar, reconsulta = nfse.reconsultar_evento, []
    leu, desfeito = asyncio.Event(), asyncio.Event()

    async def depois_de_desfeito(*args: Any, **kwargs: Any) -> Any:
        leu.set()
        await asyncio.wait_for(desfeito.wait(), 30)
        return await reconsultar(*args, **kwargs)

    async def recusar(*args: Any, **kwargs: Any) -> Any:
        reconsulta.append(asyncio.create_task(ler(cliente, pronto, f"{ref}/reconsultar", "post")))
        await asyncio.wait_for(leu.wait(), 30)
        raise CircuitoAberto(30)

    monkeypatch.setattr(nfse, "reconsultar_evento", depois_de_desfeito)
    monkeypatch.setattr(emissoes, "executar_com_circuito", recusar)
    assert (await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)).status_code == 504
    desfeito.set()
    nota = await asyncio.wait_for(reconsulta[0], 30)
    assert (nota.status_code, nota.json().get("estado")) == (200, "autorizado"), nota.text
    assert await contar(EventoV2) == 0


@pytest.mark.parametrize("repetir", [True, False])
async def test_a_recusa_nao_apaga_o_pedido_que_a_reconsulta_negou_e_a_repeticao_retomou(
    cliente, pronto, sefin, monkeypatch, repetir
) -> None:
    from app.api.v1 import emissoes

    ref = (await autorizada(cliente, pronto))["referencia"]
    executar, recusou, solto = emissoes.executar_com_circuito, [], asyncio.Event()
    na_rede, terminou = asyncio.Event(), asyncio.Event()

    async def executando(*args: Any, **kwargs: Any) -> Any:
        if not recusou:
            recusou.append(asyncio.current_task())
            raise CircuitoAberto(30)
        na_rede.set()
        await asyncio.wait_for(terminou.wait(), 30)
        return await executar(*args, **kwargs)

    monkeypatch.setattr(emissoes, "executar_com_circuito", executando)
    with _parado_ao_ler_o_pedido(lambda: asyncio.current_task() in recusou, solto) as leu:
        pedindo = asyncio.create_task(pedir(cliente, pronto, ref, "cancelamento", CANCELAR))
        await asyncio.wait_for(leu.wait(), 30)
        await _envelhecer()
        negado = await ler(cliente, pronto, f"{ref}/eventos/evento-0001/reconsultar", "post")
        assert negado.json()["estado"] == "nao_registrado", negado.text
        if repetir:
            repetindo = asyncio.create_task(pedir(cliente, pronto, ref, "cancelamento", CANCELAR))
            await asyncio.wait_for(na_rede.wait(), 30)
        solto.set()
        recusado = await asyncio.wait_for(pedindo, 30)
    if not repetir:
        assert recusado.status_code == 504 and "nada foi enviado" in recusado.text, recusado.text
        assert (await linha(EventoV2)).estado == "nao_registrado"
        return
    assert recusado.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", recusado.text
    assert (await linha(EventoV2)).estado == "situacao_incerta"
    terminou.set()
    repetido = await asyncio.wait_for(repetindo, 30)
    assert (repetido.status_code, repetido.json()["estado"]) == (201, "registrado"), repetido.text
    assert (await linha(EventoV2)).estado == "registrado" and sefin.chamadas["evento"] == 1


async def test_a_recusa_trava_a_fatura_antes_do_registro(
    cliente, pronto, sefin, monkeypatch
) -> None:
    """A reconsulta tem a fatura e vai ao registro enquanto a recusa local desfaz o pedido: ela espera a fatura sem segurar
    o registro. Na ordem inversa, as duas se esperariam."""
    from app.api.v1 import emissoes

    ref = (await autorizada(cliente, pronto))["referencia"]
    recusar, na_recusa = asyncio.Event(), asyncio.Event()

    async def circuito_aberto(*args: Any, **kwargs: Any) -> Any:
        na_recusa.set()
        await asyncio.wait_for(recusar.wait(), 30)
        raise CircuitoAberto(30)

    monkeypatch.setattr(emissoes, "executar_com_circuito", circuito_aberto)
    async with obter_sessionmaker()() as outra:
        pedindo = asyncio.create_task(pedir(cliente, pronto, ref, "cancelamento", CANCELAR))
        await asyncio.wait_for(na_recusa.wait(), 30)
        await outra.execute(select(Invoice.id).with_for_update())
        recusar.set()
        while not await outra.scalar(text(ESPERANDO_POR_ESTA)):
            assert not pedindo.done(), pedindo.result().text
            await asyncio.sleep(0.02)
        livre = select(DocumentoV2.referencia).with_for_update(nowait=True)
        assert (await outra.scalars(livre)).all() == [ref]
        await outra.commit()
    recusado = await asyncio.wait_for(pedindo, 30)
    assert recusado.status_code == 504 and "nada foi enviado" in recusado.text, recusado.text
    assert await contar(EventoV2) == 0 and sefin.chamadas["evento"] == 0
    assert (await ler(cliente, pronto, ref)).json()["estado"] == "autorizado"


async def test_o_pedido_pendente_gravado_durante_a_espera_barra_o_segundo(
    cliente, pronto, sefin
) -> None:
    """Outro pedido de cancelamento está gravando o dele com a linha do registro travada: este espera e só então confere."""
    ref = (await autorizada(cliente, pronto))["referencia"]
    async with obter_sessionmaker()() as outra:
        registro = await outra.scalar(
            select(DocumentoV2).where(DocumentoV2.referencia == ref).with_for_update()
        )
        pedindo = asyncio.create_task(pedir(cliente, pronto, ref, "cancelamento", CANCELAR))
        while not await outra.scalar(text(ESPERANDO_POR_ESTA)):
            assert not pedindo.done(), pedindo.result().text
            await asyncio.sleep(0.02)
        outra.add(
            EventoV2(
                tenant_id=registro.tenant_id,
                documento_id=registro.id,
                tipo="cancelamento",
                idempotencia="evento-0002",
                hash_pedido="0" * 64,
                estado="situacao_incerta",
            )
        )
        await outra.commit()
    barrado = await asyncio.wait_for(pedindo, 30)
    assert (barrado.status_code, barrado.json()["codigo"]) == (409, "IDEMPOTENCIA_EM_ANDAMENTO")
    assert await contar(EventoV2) == 1 and sefin.chamadas["evento"] == 0


@pytest.mark.parametrize("tipo", ["cancelamento", "confirmacao_prestador"])
async def test_onb_040_evento_incerto_provado_ou_negado_pela_consulta(
    tipo, cliente, pronto, sefin
) -> None:
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    dados = CANCELAR if tipo == "cancelamento" else {}
    sefin.erro_do_evento, sefin.processa = _ambiguo(), False
    caiu = await pedir(cliente, pronto, ref, tipo, dados)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    outro = await pedir(cliente, pronto, ref, tipo, dados, idem="evento-0002")
    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    # ONB-030: o cancelamento sem desfecho tira a nota de `autorizado`; a confirmação do prestador não.
    enquanto = "cancelamento_pendente" if tipo == "cancelamento" else "autorizado"
    assert (await ler(cliente, pronto, ref)).json()["estado"] == enquanto

    reconsulta = f"{ref}/eventos/evento-0001/reconsultar"
    sefin.erro_da_consulta_do_evento = _ambiguo()
    assert (await ler(cliente, pronto, reconsulta, "post")).status_code == 504
    sefin.erro_da_consulta_do_evento = None
    cedo = await ler(cliente, pronto, reconsulta, "post")
    assert cedo.json()["estado"] == "situacao_incerta"
    await _envelhecer()
    negado = await ler(cliente, pronto, reconsulta, "post")
    assert negado.json()["estado"] == "nao_registrado"
    assert (await ler(cliente, pronto, ref)).json()["estado"] == "autorizado"

    # A mesma chave vai de novo, cai de novo, e desta vez a SEFIN registrou.
    sefin.processa = True
    de_novo = await pedir(cliente, pronto, ref, tipo, dados)
    # O serviço consulta o evento depois da queda, no cancelamento e nos do catálogo: sai registrado na hora.
    assert de_novo.status_code == 201 and de_novo.json()["estado"] == "registrado", de_novo.text
    assert (await ler(cliente, pronto, ref)).json()["estado"] == (
        "cancelado" if tipo == "cancelamento" else "autorizado"
    )
    assert (await ler(cliente, pronto, reconsulta, "post")).json()["ja_existia"] is True
    xml = await ler(cliente, pronto, f"{ref}/eventos/{tipo}/1/xml")
    assert xml.status_code == 200 and doc["chave"].encode() in xml.content


async def test_onb_040_cancelamento_provado_so_pela_reconsulta(cliente, pronto, sefin) -> None:
    """Nem a consulta logo depois da queda respondeu: a reconsulta acha o evento e cancela a nota."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    assert (await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)).status_code == 504
    sefin.erro_da_consulta_do_evento = None
    assert (await ler(cliente, pronto, ref)).json()["estado"] == "cancelamento_pendente"
    feito = await ler(cliente, pronto, f"{ref}/reconsultar", "post")
    assert feito.status_code == 200 and feito.json()["estado"] == "cancelado", feito.text
    assert (await ler(cliente, pronto, ref)).json()["estado"] == "cancelado"
    gravado = await linha(FiscalDocument)
    assert gravado.cancelado_em is not None
    async with obter_sessionmaker()() as sessao:
        tipos = (
            await sessao.scalars(
                InvoiceEvent.__table__.select().with_only_columns(InvoiceEvent.tipo)
            )
        ).all()
    assert "cancelamento" in tipos


async def test_reconsulta_de_evento_sem_certificado(cliente, pronto, sefin, sessao_db, app_teste):
    """Com a SEFIN real configurada, a pergunta precisa do A1: sem ele é 422, e o evento continua incerto."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    await sessao_db.execute(update(TenantCertificate).values(ativo=False))
    await sessao_db.commit()
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="nacional"
    )
    resposta = await ler(cliente, pronto, f"{ref}/eventos/evento-0001/reconsultar", "post")
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
    assert (await linha(EventoV2)).estado == "situacao_incerta"


async def test_reconsulta_do_evento_fecha_o_cliente_que_abriu(
    cliente, pronto, sefin, monkeypatch
) -> None:
    """Com a SEFIN real, quem abre o cliente mTLS o fecha, também quando a consulta falha."""
    from app.nfse import servico

    doc = await autorizada(cliente, pronto)
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    await pedir(cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)
    fechados: list[bool] = []

    class ClienteReal:
        consultar_evento = staticmethod(sefin.consultar_evento)

        def fechar(self) -> None:
            fechados.append(True)

    async def abrir(*_a: Any, **_k: Any) -> Any:
        return ClienteReal(), True

    monkeypatch.setattr(servico, "_cliente_da_reconciliacao", abrir)
    rota = f"{doc['referencia']}/eventos/evento-0001/reconsultar"
    assert (await ler(cliente, pronto, rota, "post")).status_code == 504
    sefin.erro_da_consulta_do_evento = None
    assert (await ler(cliente, pronto, rota, "post")).json()["estado"] == "registrado"
    assert fechados == [True, True]


async def test_onb_052_xml_de_cada_sequencia(cliente, pronto, sefin) -> None:
    """Com a sequência 2 registrada, a 1 continua servida, cada uma com o seu XML; a 3 não existe."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    for n in (1, 2):
        sefin.marca = f"pedido-{n}"
        feito = await pedir(cliente, pronto, ref, "confirmacao_prestador", {}, f"evento-000{n}")
        assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", n), feito.text
    for n in (1, 2):
        xml = await ler(cliente, pronto, f"{ref}/eventos/confirmacao_prestador/{n}/xml")
        assert xml.status_code == 200 and f"pedido-{n}".encode() in xml.content
    assert (
        await ler(cliente, pronto, f"{ref}/eventos/confirmacao_prestador/3/xml")
    ).status_code == 409
    lista = (await ler(cliente, pronto, f"{ref}/eventos")).json()
    assert [(e["idempotencia"], e["sequencia"]) for e in lista] == [
        ("evento-0001", 1),
        ("evento-0002", 2),
    ]


async def test_evento_confirmado_pela_v1_fecha_o_incerto_do_v2(cliente, pronto, sefin) -> None:
    """O v2 ficou em dúvida e a v1 repetiu o pedido: uma linha só, e a reconsulta do v2 acha a dela."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    dados = {"cMotivo": "1"}
    assert (await pedir(cliente, pronto, ref, "rejeicao_prestador", dados)).status_code == 504
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = None
    fatura = await linha(Invoice)
    v1 = await cliente.post(
        f"/v1/emissoes/{fatura.id}/eventos",
        json={"codigo": "202205", "campos": dados},
        headers=cabecalho(pronto),
    )
    assert v1.status_code == 200, v1.text
    consultas = sefin.chamadas["consultar_evento"]
    feito = await ler(cliente, pronto, f"{ref}/eventos/evento-0001/reconsultar", "post")
    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 1), feito.text
    assert sefin.chamadas["consultar_evento"] == consultas  # a prova já estava gravada
    async with obter_sessionmaker()() as sessao:
        tipos = (await sessao.scalars(select(InvoiceEvent.tipo))).all()
    assert tipos.count("evento_202205") == 1 and sefin.chamadas["evento"] == 1


async def test_evento_de_outros_campos_na_sequencia_nao_prova_o_do_v2(
    cliente, pronto, sefin
) -> None:
    """A SEFIN tem, naquela sequência, a rejeição por outro motivo: ela é gravada, e o pedido do v2 não foi registrado."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    sefin.processa = False
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    await pedir(cliente, pronto, ref, "rejeicao_prestador", {"cMotivo": "1"})
    sefin.erro_da_consulta_do_evento = None
    sefin.eventos[(doc["chave"], "202205", 1)] = evento_xml(
        doc["chave"], "202205", grupo="<cMotivo>2</cMotivo>"
    )
    await _envelhecer()
    negado = await ler(cliente, pronto, f"{ref}/eventos/evento-0001/reconsultar", "post")
    assert negado.json()["estado"] == "nao_registrado", negado.text
    async with obter_sessionmaker()() as sessao:
        gravado = (
            await sessao.scalars(select(InvoiceEvent).where(InvoiceEvent.tipo == "evento_202205"))
        ).one()
    assert gravado.requisicao["campos"] == {"cMotivo": "2"}


async def test_onb_040_outro_envio_recente_do_evento_nao_deixa_provar_a_ausencia(
    cliente, pronto, sefin
) -> None:
    """A série da nota é uma só: o passo que a `/v1` gravou antes da rede, há menos de dez minutos, segura o pedido."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    sefin.erro_do_evento, sefin.processa = _ambiguo(), False
    await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    await _envelhecer()
    await gravar(
        "INSERT INTO invoice_events (id, tenant_id, invoice_id, tipo, sequencia, requisicao, created_at) "
        "SELECT gen_random_uuid(), tenant_id, invoice_id, tipo, sequencia, requisicao, clock_timestamp() "
        "FROM invoice_events WHERE tipo = 'cancelamento_iniciado'"
    )
    reconsulta = f"{ref}/eventos/evento-0001/reconsultar"
    assert (await ler(cliente, pronto, reconsulta, "post")).json()["estado"] == "situacao_incerta"
    await _envelhecer()
    assert (await ler(cliente, pronto, reconsulta, "post")).json()["estado"] == "nao_registrado"


async def test_queda_antes_de_o_servico_gravar_o_pedido(cliente, pronto, sefin) -> None:
    """O `EventoV2` foi confirmado e o processo caiu antes do pedido do serviço: nada saiu, nada a perguntar."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    await gravar("DELETE FROM invoice_events WHERE tipo LIKE 'cancelamento%'")
    consultas = sefin.chamadas["consultar_evento"]
    reconsulta = f"{ref}/eventos/evento-0001/reconsultar"
    assert (await ler(cliente, pronto, reconsulta, "post")).json()["estado"] == "situacao_incerta"
    await _envelhecer()
    assert (await ler(cliente, pronto, reconsulta, "post")).json()["estado"] == "nao_registrado"
    assert sefin.chamadas["consultar_evento"] == consultas


async def test_outra_requisicao_retoma_a_serie_e_o_evento_fica_incerto(
    cliente, pronto, sefin, monkeypatch
) -> None:
    """O pedido do v2 saiu e perdeu a vez: 409, e o evento não é apagado, porque pode existir na SEFIN."""
    from app.nfse import evento_em_voo

    doc = await autorizada(cliente, pronto)
    original = evento_em_voo.depois_da_rede

    async def perdida(*a: Any, **k: Any) -> Any:
        return (await original(*a, **k))[0], False

    monkeypatch.setattr(evento_em_voo, "depois_da_rede", perdida)
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    resposta = await pedir(cliente, pronto, doc["referencia"], "confirmacao_prestador", {})
    assert resposta.status_code == 409 and resposta.json()["pode_ter_sido_processada"] is True
    assert (await linha(EventoV2)).estado == "situacao_incerta"


async def test_cancelada_pela_substituta_no_meio_deixa_o_evento_para_a_reconsulta(
    cliente, pronto, sefin, monkeypatch
) -> None:
    """A nota foi cancelada por substituição enquanto o 101101 esperava: não há linha de cancelamento a marcar."""
    from app.api.v1 import emissoes

    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    original = emissoes.cancelar_emissao

    async def substituida(*a: Any, **k: Any) -> Any:
        saida = await original(*a, **k)
        await gravar("UPDATE invoice_events SET tipo = 'substituicao' WHERE tipo = 'cancelamento'")
        return saida

    monkeypatch.setattr(emissoes, "cancelar_emissao", substituida)
    feito = await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    assert feito.status_code == 201 and feito.json()["estado"] == "situacao_incerta", feito.text
    assert (await ler(cliente, pronto, ref)).json()["estado"] == "cancelado"


@pytest.mark.parametrize("motivo", MOTIVOS_SEM_PROVA)
@pytest.mark.parametrize(
    ("tipo", "codigo", "dados"),
    [("cancelamento", "101101", CANCELAR), ("confirmacao_prestador", "202201", {})],
)
async def test_onb_031_xml_que_nao_prova_o_evento_fica_incerto(
    tipo, codigo, dados, motivo, cliente, pronto, sefin
) -> None:
    """Nem na resposta, nem na consulta, nem na reconsulta: a nota não muda, e o XML recebido fica na trilha uma vez."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    ruim = sem_prova(doc["chave"], codigo)[motivo]
    sefin.devolve = lambda _xml: ruim
    assert (await pedir(cliente, pronto, ref, tipo, dados)).status_code == 504
    assert (await linha(EventoV2)).estado == "situacao_incerta"
    for _ in range(2):
        reconsulta = await ler(cliente, pronto, f"{ref}/eventos/evento-0001/reconsultar", "post")
        assert reconsulta.status_code == 504, reconsulta.text
    esperado = "cancelamento_pendente" if tipo == "cancelamento" else "autorizado"
    assert (await ler(cliente, pronto, ref)).json()["estado"] == esperado
    xml = await ler(cliente, pronto, f"{ref}/eventos/{tipo}/1/xml")
    assert xml.status_code == 409
    async with obter_sessionmaker()() as sessao:
        trilha = (await sessao.scalars(select(InvoiceEvent))).all()
    recebido = ruim.decode("utf-8", errors="replace").replace("\x00", "\ufffd")
    guardados = [e for e in trilha if (e.resposta or {}).get("xml_recebido") is not None]
    assert [e.status for e in guardados] == ["falhou", "sem_prova"]
    assert {e.resposta["xml_recebido"] for e in guardados} == {recebido}
    assert all(e.xml_evento is None for e in guardados)
    # Com o XML certo na SEFIN, a mesma reconsulta fecha o evento.
    certo = evento_xml(doc["chave"], codigo)
    sefin.eventos[(doc["chave"], codigo, 1)] = certo
    feito = await ler(cliente, pronto, f"{ref}/eventos/evento-0001/reconsultar", "post")
    assert feito.json()["estado"] == "registrado", feito.text


@pytest.mark.parametrize(
    ("tipo", "dados"), [("cancelamento", CANCELAR), ("confirmacao_prestador", {})]
)
async def test_onb_052_xml_grande_e_servido_inteiro(tipo, dados, cliente, pronto, sefin) -> None:
    doc = await autorizada(cliente, pronto)
    sefin.marca = "x" * 60_000
    assert (await pedir(cliente, pronto, doc["referencia"], tipo, dados)).status_code == 201
    xml = await ler(cliente, pronto, f"{doc['referencia']}/eventos/{tipo}/1/xml")
    assert xml.content == next(iter(sefin.eventos.values())) and len(xml.content) > 60_000


@pytest.mark.parametrize("texto", ["  {}", "{} \u20ac", "{} \x07", "{}\x00", "{}\n"])
@pytest.mark.parametrize(
    ("tipo", "dados", "campo"),
    [
        ("cancelamento", CANCELAR, "x_motivo"),
        ("rejeicao_prestador", {"cMotivo": "9", "xMotivo": "Servico nao foi prestado"}, "xMotivo"),
    ],
)
async def test_onb_040_dados_fora_do_leiaute_nao_ficam_na_linha_do_tempo(
    tipo, dados, campo, texto, cliente, pronto, sefin, monkeypatch
) -> None:
    """Recusado antes de gravar o `EventoV2`: o serviço nem é chamado, e a correção usa a mesma chave."""
    from app.api.v1 import emissoes

    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]

    async def nao_chega(*_a: Any, **_k: Any) -> None:
        raise AssertionError("o v2 gravou o evento e chamou o serviço com dados fora do leiaute")

    with monkeypatch.context() as trocado:
        trocado.setattr(emissoes, "cancelar_emissao", nao_chega)
        trocado.setattr(emissoes, "registrar_evento", nao_chega)
        ruim = {**dados, campo: texto.format(dados[campo])}
        recusa = await pedir(cliente, pronto, ref, tipo, ruim)
    assert recusa.status_code == 422 and recusa.json()["codigo"] == "PEDIDO_INVALIDO", recusa.text
    assert dados[campo] not in recusa.text
    assert (await ler(cliente, pronto, f"{ref}/eventos")).json() == []
    assert (await pedir(cliente, pronto, ref, tipo, dados)).status_code == 201


@pytest.mark.parametrize("texto", ["{} \u20ac", "{} \x07"])
async def test_v1_texto_fora_do_leiaute_e_422_sem_envio(texto, cliente, pronto, sefin) -> None:
    await autorizada(cliente, pronto)
    fatura = await linha(Invoice)
    motivo = texto.format("Servico nao foi prestado")
    for rota, corpo in (
        ("cancelamento", {"c_motivo": "1", "x_motivo": motivo}),
        ("eventos", {"codigo": "202205", "campos": {"cMotivo": "9", "xMotivo": motivo}}),
    ):
        resposta = await cliente.post(
            f"/v1/emissoes/{fatura.id}/{rota}", json=corpo, headers=cabecalho(pronto)
        )
        assert resposta.status_code == 422, resposta.text
    assert sefin.chamadas["evento"] == 0


async def test_evento_simultaneo_envia_uma_vez(cliente, pronto, sefin) -> None:
    doc = await autorizada(cliente, pronto)
    sefin.espera = threading.Event()
    argumentos = (cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)
    primeira = asyncio.create_task(pedir(*argumentos))
    for _ in range(500):
        if sefin.chamadas["evento"]:
            break
        await asyncio.sleep(0.01)
    segunda = await pedir(*argumentos)
    sefin.espera.set()
    assert (await primeira).json()["estado"] == "registrado"
    assert (segunda.status_code, segunda.json()["estado"]) == (200, "situacao_incerta")
    assert sefin.chamadas["evento"] == 1


async def test_referencia_inexistente_e_404(cliente, pronto) -> None:
    ref = referencia()
    for metodo, sufixo in (
        ("get", ""),
        ("post", "/reconsultar"),
        ("get", "/xml"),
        ("get", "/pdf"),
        ("get", "/eventos"),
        ("post", "/eventos/evento-0001/reconsultar"),
        ("get", "/eventos/cancelamento/1/xml"),
    ):
        assert (await ler(cliente, pronto, ref + sufixo, metodo)).status_code == 404, sufixo


async def test_reconsulta_que_perde_a_corrida_le_o_que_esta_gravado(
    cliente, pronto, sefin, monkeypatch
) -> None:
    """Outra requisição conclui a fatura entre a leitura e a pergunta, ou entre a pergunta e a gravação."""
    from app.nfse import servico, tentativa

    sefin.erro, sefin.processa = _ambiguo(), False
    corpo = pedido()
    await emitir(cliente, pronto, corpo)
    await _envelhecer()
    reconsulta = f"{corpo['referencia']}/reconsultar"

    async def ja_concluida(*_a: Any, **_k: Any) -> Any:
        raise servico.ReconciliacaoInvalida("fatura já concluída")

    monkeypatch.setattr(servico, "_consultar_e_concluir", ja_concluida)
    igual = await ler(cliente, pronto, reconsulta, "post")
    assert igual.status_code == 200 and igual.json()["estado"] == "situacao_incerta"

    async def recusada_no_meio(sessao: Any, *, invoice_id: Any, **_k: Any) -> Any:
        negada = await tentativa.ultima(sessao, invoice_id)
        assert negada is not None and not negada.recente
        await sessao.commit()
        await gravar("UPDATE invoices SET status = 'rejected'")
        return None, negada

    monkeypatch.setattr(servico, "_consultar_e_concluir", recusada_no_meio)
    depois = await ler(cliente, pronto, reconsulta, "post")
    assert depois.json()["estado"] == "rejeitado", depois.text


async def test_reconsulta_sem_certificado(cliente, pronto, sefin, sessao_db, app_teste) -> None:
    sefin.erro = sefin.erro_da_consulta = _ambiguo()
    corpo = pedido()
    await emitir(cliente, pronto, corpo)
    await sessao_db.execute(update(TenantCertificate).values(ativo=False))
    await sessao_db.commit()
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="nacional"
    )
    resposta = await ler(cliente, pronto, f"{corpo['referencia']}/reconsultar", "post")
    assert resposta.status_code == 422 and "certificado" in resposta.text


async def test_fatura_removida_deixa_o_registro_responder(cliente, pronto, sefin) -> None:
    doc = await autorizada(cliente, pronto)
    await gravar("DELETE FROM invoices")
    lido = (await ler(cliente, pronto, doc["referencia"])).json()
    assert (lido["estado"], lido["chave"]) == ("autorizado", None)


async def test_danfse_que_nao_sai_e_409(cliente, pronto, sefin, monkeypatch) -> None:
    from app.api.v2 import nfse

    doc = await autorizada(cliente, pronto)

    def falha(_xml: Any, **_: Any) -> bytes:
        raise nfse.ErroDanfse("XML sem o que o DANFSe exige")

    monkeypatch.setattr(nfse, "gerar_do_xml", falha)
    resposta = await ler(cliente, pronto, f"{doc['referencia']}/pdf")
    assert resposta.status_code == 409 and resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"


async def test_evento_barrado_pela_producao_ou_pelo_circuito_nao_deixa_rastro(
    cliente, pronto, sefin, monkeypatch
) -> None:
    """Documento de produção sem habilitação e circuito aberto: nada sai e a `idempotencia` fica livre."""
    from app.api.v1 import emissoes

    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    await gravar("UPDATE fiscal_documents SET ambiente = 'producao'")
    producao = await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    assert producao.status_code == 403, producao.text
    await gravar("UPDATE fiscal_documents SET ambiente = 'homologacao'")

    async def aberto(*_a: Any, **_k: Any) -> None:
        raise CircuitoAberto(30)

    monkeypatch.setattr(emissoes, "executar_com_circuito", aberto)
    circuito = await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    assert circuito.status_code == 504 and "nada foi enviado" in circuito.text
    assert await contar(EventoV2) == 0 and sefin.chamadas["evento"] == 0


async def test_onb_040_repeticao_do_nao_registrado_guarda_o_pedido_e_confere_o_estado(
    cliente, pronto, sefin, monkeypatch
) -> None:
    """Circuito aberto devolve o pedido ao que era; cancelada por outro pedido, a repetição não transmite."""
    from app.api.v1 import emissoes

    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    sefin.processa, sefin.erro_do_evento = False, _ambiguo()
    await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    await _envelhecer()
    rota = f"{ref}/eventos/evento-0001/reconsultar"
    assert (await ler(cliente, pronto, rota, "post")).json()["estado"] == "nao_registrado"
    sefin.processa, sefin.erro_do_evento = True, None
    antes = await linha(EventoV2)

    async def aberto(*_a: Any, **_k: Any) -> None:
        raise CircuitoAberto(30)

    with monkeypatch.context() as troca:
        troca.setattr(emissoes, "executar_com_circuito", aberto)
        barrado = await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    assert barrado.status_code == 504 and "nada foi enviado" in barrado.text
    depois = await linha(EventoV2)
    assert (depois.id, depois.estado, depois.created_at) == (
        antes.id,
        "nao_registrado",
        antes.created_at,
    )

    outro = await cliente.post(
        f"{BASE}/{ref}/eventos",
        json={"tipo": "cancelamento", "idempotencia": "evento-0002", "dados": CANCELAR},
        headers=cabecalho(pronto),
    )
    assert outro.json()["estado"] == "registrado", outro.text
    enviados = sefin.chamadas["evento"]
    repetido = await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)
    assert repetido.status_code == 409, repetido.text
    assert repetido.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert sefin.chamadas["evento"] == enviados


async def test_evento_decidido_enquanto_a_reconsulta_esperava(
    cliente, pronto, sefin, monkeypatch
) -> None:
    from app.nfse import eventos

    doc = await autorizada(cliente, pronto)
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    await pedir(cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)

    async def no_meio(*_a: Any, **_k: Any) -> None:
        await gravar("UPDATE eventos_v2 SET estado = 'nao_registrado'")

    monkeypatch.setattr(eventos, "reconsultar", no_meio)
    rota = f"{doc['referencia']}/eventos/evento-0001/reconsultar"
    resposta = (await ler(cliente, pronto, rota, "post")).json()
    assert (resposta["estado"], resposta["ja_existia"]) == ("nao_registrado", True)


async def test_capacidades_da_nfse(cliente, pronto) -> None:
    corpo = (await cliente.get("/v2/capacidades", headers=cabecalho(pronto))).json()
    modelos = {m["modelo"]: m for m in corpo["modelos"]}
    nacional = modelos["nfse-nacional"]
    assert nacional["motor_v2"] and nacional["conteudo_fiscal"]["tributos"] == "pedido"
    assert {e["tipo"] for e in nacional["eventos"] if e["implementado"]} == {
        "cancelamento",
        "confirmacao_prestador",
        "rejeicao_prestador",
    }
    municipal = modelos["nfse-municipal"]
    assert municipal["motor_v2"] and municipal["conteudo_fiscal"]["tributos"] == "pedido"
    assert municipal["leiaute"]["versao"] == "2.04"
    assert municipal["servicos"]["series"] and not municipal["servicos"]["status_servico"]
    assert [e["tipo"] for e in municipal["eventos"] if e["implementado"]] == ["cancelamento"]


@pytest.mark.parametrize(
    ("troca", "esperado"),
    [
        (('versao="1.02"', 'versao="1.01"'), "1.01"),
        (('versao="1.02"', 'versao="1.03"'), None),
        (("<", ""), None),
    ],
)
async def test_onb_090_leiaute_da_resposta_e_o_do_documento(
    cliente, pronto, sefin, troca, esperado
) -> None:
    """Homologação emite 1.02 (ADR 0017): a resposta diz a versão do XML; a que o motor não reconhece não é declarada."""
    doc = await autorizada(cliente, pronto)
    assert doc["leiaute"] == {
        "versao": "1.02",
        "pacote": "esquemas XSD 1.02 da NFS-e nacional (NT 009)",
    }

    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(select(FiscalDocument))
        assert 'versao="1.02"' in documento.xml_autorizado
        documento.xml_autorizado = documento.xml_autorizado.replace(*troca)
        await sessao.commit()
    lido = await ler(cliente, pronto, doc["referencia"])
    assert lido.status_code == 200, lido.text
    assert esperado or lido.json()["estado"] == "situacao_incerta"
    assert (lido.json()["leiaute"] or {}).get("versao") == esperado


@pytest.mark.parametrize(
    ("troca", "esperado"), [(('versao="1.02"', 'versao="1.01"'), "1.01"), (("<", ""), None)]
)
async def test_onb_090_sem_nota_o_leiaute_e_o_da_dps_enviada(
    cliente, pronto, sefin, troca, esperado
) -> None:
    sefin.erro, sefin.processa = _ambiguo(), False
    corpo = pedido()
    assert (await emitir(cliente, pronto, corpo)).status_code == 504
    incerto = (await ler(cliente, pronto, corpo["referencia"])).json()
    assert (incerto["estado"], incerto["leiaute"]["versao"]) == ("situacao_incerta", "1.02")

    async with obter_sessionmaker()() as sessao:
        envio = await sessao.scalar(
            select(InvoiceEvent).where(InvoiceEvent.xml_evento.is_not(None))
        )
        envio.xml_evento = envio.xml_evento.replace(*troca)
        await sessao.commit()
    lido = (await ler(cliente, pronto, corpo["referencia"])).json()
    assert (lido["leiaute"] or {}).get("versao") == esperado


async def test_onb_090_sem_xml_nenhum_o_leiaute_nao_e_declarado(cliente, pronto, sefin) -> None:
    corpo = pedido()
    await emitir(cliente, pronto, corpo)
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(text("DELETE FROM invoices"))
        await sessao.commit()
    lido = await ler(cliente, pronto, corpo["referencia"])
    assert lido.status_code == 200, lido.text
    assert lido.json()["leiaute"] is None


# ---------------------------------------------------------------------------- leiaute e avisos


async def test_onb_032_124_o_leiaute_informado_e_o_do_xml_da_nota(
    cliente, pronto, sefin, sessao_db
) -> None:
    """Homologação sai em 1.02 (ADR 0017), e é isso que a resposta diz; sem XML, a versão que sairia."""
    doc = await autorizada(cliente, pronto)
    xml = (await linha(FiscalDocument)).xml_autorizado
    assert 'versao="1.02"' in xml and doc["leiaute"]["versao"] == "1.02"
    assert (await ler(cliente, pronto, doc["referencia"])).json()["leiaute"] == doc["leiaute"]

    await sessao_db.execute(
        update(FiscalDocument).values(xml_autorizado=xml.replace('versao="1.02"', 'versao="1.01"'))
    )
    await sessao_db.commit()
    assert (await ler(cliente, pronto, doc["referencia"])).json()["leiaute"]["versao"] == "1.01"

    sefin.erro, sefin.processa = _rejeicao(), False
    rejeitada = await emitir(cliente, pronto, pedido())
    assert rejeitada.json()["estado"] == "rejeitado"
    assert rejeitada.json()["leiaute"]["versao"] == "1.02"


async def _avisos(sessao_db) -> list[tuple[str, dict[str, Any]]]:
    from app.db.models.ops import WebhookDelivery
    from sqlalchemy import select

    entregas = await sessao_db.scalars(select(WebhookDelivery).order_by(WebhookDelivery.created_at))
    return [(e.tipo_evento, e.payload) for e in entregas]


async def test_onb_060_126_um_aviso_por_mudanca_com_o_corpo_minimo_do_v2(
    cliente, pronto, sefin, sessao_db
) -> None:
    configurado = await cliente.post(
        "/v1/me/webhook", json={"url": "https://erp.example.com/webhook"}, headers=cabecalho(pronto)
    )
    assert configurado.status_code in (200, 201), configurado.text
    doc = await autorizada(cliente, pronto)
    await pedir(cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)
    avisos = await _avisos(sessao_db)
    assert [(tipo, a["estado"]) for tipo, a in avisos] == [
        ("documento.estado_alterado", "autorizado"),
        ("evento.registrado", "autorizado"),
        ("documento.estado_alterado", "cancelado"),
    ]
    assert [a["sequencia_aviso"] for _, a in avisos] == [1, 2, 3]

    sefin.erro, sefin.processa = _rejeicao(), False
    recusada = pedido()
    assert (await emitir(cliente, pronto, recusada)).json()["estado"] == "rejeitado"
    (tipo, aviso) = (await _avisos(sessao_db))[-1]
    assert (tipo, aviso["estado"], aviso["referencia"]) == (
        "documento.estado_alterado",
        "rejeitado",
        recusada["referencia"],
    )
    assert set(avisos[0][1]) == {"modelo", "referencia", "estado", "sequencia_aviso", "ocorrido_em"}


async def test_onb_126_nota_do_v2_concluida_pelo_varredor_gera_o_aviso_do_v2(
    cliente, pronto, sefin, sessao_db
) -> None:
    """Quem conclui é a reconciliação da v1: o aviso é o do v2, e o registro já sai `autorizado`."""
    from app.db.models.invoice import Invoice as Fatura
    from app.nfse import servico
    from sqlalchemy import select

    await cliente.post(
        "/v1/me/webhook", json={"url": "https://erp.example.com/webhook"}, headers=cabecalho(pronto)
    )
    sefin.erro, sefin.erro_da_consulta = _ambiguo(), _indisponivel()
    corpo = pedido()
    assert (await emitir(cliente, pronto, corpo)).status_code == 504
    sefin.erro_da_consulta = None
    fatura = await sessao_db.scalar(select(Fatura))
    tenant = await sessao_db.get(Tenant, fatura.tenant_id)
    await servico.reconciliar_emissao(
        sessao_db, tenant=tenant, invoice_id=fatura.id, adapter=SefinMockAdapter(fatura.ambiente)
    )
    await sessao_db.commit()
    avisos = await _avisos(sessao_db)
    assert [t for t, _ in avisos] == ["documento.estado_alterado"] * 2
    assert avisos[-1][1]["estado"] == "autorizado"
    assert (await linha(DocumentoV2)).estado == "autorizado"
