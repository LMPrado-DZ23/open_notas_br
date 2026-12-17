"""Contrato v2 da NFS-e nacional (ONB-120 a 123): emissão, reconsulta, XML, DANFSe e eventos, com PostgreSQL real.

A SEFIN é falsa e conta cada chamada; nada fica travado no banco enquanto ela responde (vigia estrito).
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import uuid
from collections import Counter
from typing import Any

import pytest
from app.api.v1 import nfe_emissao
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant, TenantCertificate, TenantFiscalConfig
from app.db.session import obter_sessionmaker
from app.nfse.adapter import RespostaEvento, SefinMockAdapter
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import text, update

from tests.contrato_v2_transportes_comum import contar, gravar, linha, referencia
from tests.nfe_comum import tenant_com_escopo
from tests.test_integracoes import cabecalho, pronto

__all__ = ["pronto"]

BASE = "/v2/nfse-nacional/documentos"
CANCELAR = {"c_motivo": "1", "x_motivo": "Servico nao foi prestado ao tomador"}
EMITIR = SefinMockAdapter.emitir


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
        codigo = next(c for c in ("101101", "202201", "202205") if f"e{c}".encode() in pedido)
        xml = f"<evento><chNFSe>{chave}</chNFSe><e{codigo}/></evento>".encode()
        if self.processa:
            self.eventos[(chave, codigo, 1)] = xml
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
            extra={"c_nbs": "123456789", "c_ind_op": "999999", "c_class_trib": "000001"}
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
    assert cert.status_code == 422 and cert.json()["codigo"] == "PEDIDO_INVALIDO", cert.text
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
            "UPDATE tenant_fiscal_configs SET aderente_emissor_nacional = false, "
            "aderente_confirmado_em = now()"
        )
    )
    await sessao_db.commit()
    resposta = await emitir(cliente, pronto, pedido())
    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    assert "/v1/emissoes" in resposta.text and await contar(Invoice) == 0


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
    assert resposta.status_code == 409, resposta.text
    assert await contar(EventoV2) == 0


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

    reconsulta = f"{ref}/eventos/evento-0001/reconsultar"
    sefin.erro_da_consulta_do_evento = _ambiguo()
    assert (await ler(cliente, pronto, reconsulta, "post")).status_code == 504
    sefin.erro_da_consulta_do_evento = None
    cedo = await ler(cliente, pronto, reconsulta, "post")
    assert cedo.json()["estado"] == "situacao_incerta"
    await _envelhecer()
    negado = await ler(cliente, pronto, reconsulta, "post")
    assert negado.json()["estado"] == "nao_registrado"

    # A mesma chave vai de novo, cai de novo, e desta vez a SEFIN registrou.
    sefin.processa = True
    de_novo = await pedir(cliente, pronto, ref, tipo, dados)
    if tipo != "cancelamento":
        assert de_novo.status_code == 504, de_novo.text
        feito = await ler(cliente, pronto, reconsulta, "post")
        assert feito.json()["estado"] == "registrado", feito.text
        repetida = await ler(cliente, pronto, reconsulta, "post")
        assert repetida.json()["ja_existia"] is True
    else:
        # O serviço já consulta o evento depois da queda: sai registrado na hora.
        assert de_novo.status_code == 201 and de_novo.json()["estado"] == "registrado"
        assert (await ler(cliente, pronto, ref)).json()["estado"] == "cancelado"
    xml = await ler(cliente, pronto, f"{ref}/eventos/{tipo}/1/xml")
    assert xml.status_code == 200 and doc["chave"].encode() in xml.content


async def test_onb_040_cancelamento_provado_so_pela_reconsulta(cliente, pronto, sefin) -> None:
    """Nem a consulta logo depois da queda respondeu: a reconsulta acha o evento e cancela a nota."""
    doc = await autorizada(cliente, pronto)
    ref = doc["referencia"]
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    assert (await pedir(cliente, pronto, ref, "cancelamento", CANCELAR)).status_code == 504
    sefin.erro_da_consulta_do_evento = None
    feito = await ler(cliente, pronto, f"{ref}/eventos/evento-0001/reconsultar", "post")
    assert feito.status_code == 200 and feito.json()["estado"] == "registrado", feito.text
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
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"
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
    from app.nfse import servico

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

    async def recusada_no_meio(*_a: Any, **_k: Any) -> Any:
        await gravar("UPDATE invoices SET status = 'rejected'")
        return None, True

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

    def falha(_documento: Any) -> bytes:
        raise nfse.ErroDanfse("XML sem o que o DANFSe exige")

    monkeypatch.setattr(nfse, "gerar_pdf_do_documento", falha)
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


async def test_evento_decidido_enquanto_a_reconsulta_esperava(
    cliente, pronto, sefin, monkeypatch
) -> None:
    from app.nfse import eventos

    doc = await autorizada(cliente, pronto)
    sefin.erro_do_evento = sefin.erro_da_consulta_do_evento = _ambiguo()
    await pedir(cliente, pronto, doc["referencia"], "cancelamento", CANCELAR)

    async def no_meio(*_a: Any, **_k: Any) -> bytes:
        await gravar("UPDATE eventos_v2 SET estado = 'nao_registrado'")
        return b"<evento/>"

    monkeypatch.setattr(eventos, "consultar_registro", no_meio)
    rota = f"{doc['referencia']}/eventos/evento-0001/reconsultar"
    resposta = (await ler(cliente, pronto, rota, "post")).json()
    assert (resposta["estado"], resposta["ja_existia"]) == ("nao_registrado", True)


async def test_capacidades_da_nfse(cliente, pronto) -> None:
    corpo = (await cliente.get("/v2/capacidades", headers=cabecalho(pronto))).json()
    modelos = {m["modelo"]: m for m in corpo["modelos"]}
    nacional = modelos["nfse-nacional"]
    assert nacional["motor_v2"] and nacional["conteudo_fiscal"]["tributos"] == (
        "configuracao_do_tenant"
    )
    assert {e["tipo"] for e in nacional["eventos"] if e["implementado"]} == {
        "cancelamento",
        "confirmacao_prestador",
        "rejeicao_prestador",
    }
    assert modelos["nfse-municipal"]["motor_v2"] is False
    assert modelos["nfse-municipal"]["motor_v1"] is True
