"""Conciliação financeira, ECONF (110750), e o cancelamento dela (110751) pelo `/v2`: NT 2024.002 v1.00.

O autorizador é um dublê do transporte: a NF-e e a NFC-e saem autorizadas em homologação, e os eventos respondem como o
leiaute oficial. Nenhum endereço é chamado.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from app.api.v2 import documentos
from app.contrato_v2.econf import DetPagEconfIn
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.pedido import hash_canonico
from app.core.catalogo_erros import ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA, hoje_em_brasilia
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import econf, evento_servico
from app.nfe.evento_proprio import conferir_datas, ler_nota
from app.nfe.validacao import validar_xml
from lxml import etree
from sqlalchemy import select, update

from tests.contrato_v2_comum import (
    NS,
    cabecalho,
    envelhecer_envios,
    evento_enviado,
    pedido,
    pedido_nfce,
    prot_nfe,
    referencia,
    resposta_homologacao,
    ret_evento,
    situacao,
)
from tests.nfe_comum import retorno_evento, tenant_com_escopo
from tests.test_produtor_rural_rotas import CPF, SERIE, _emitente, produtor

__all__ = ["produtor"]

URL_SVRS = "https://homologacao.svrs.invalida/nfe/evento"
URL_CONSULTA_55 = "https://homologacao.sefaz.invalida/nfe/consulta"
URL_EVENTO_65 = "https://homologacao.sefaz.invalida/nfce/evento"
CNPJ_LOJA = "11222333000181"
AUTORIZACAO = "AUT-SIGILO-9981"


@pytest.fixture(autouse=True)
def _rede_sem_trava_estrita(rede_sem_trava):
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


def _endereco(servico, url, *, uf="GO", modelo="55", autorizador=None) -> WebserviceSefaz:
    return WebserviceSefaz(
        uf=uf,
        modelo=modelo,
        ambiente="2",
        servico=servico,
        url=url,
        versao_soap="1.2",
        versao_layout="4.00",
        fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        autorizador=autorizador,
    )


@pytest.fixture
async def enderecos(sessao_db, tenant_pronto):
    evento = ServicoSefaz.NFE_RECEPCAO_EVENTO
    consulta = ServicoSefaz.NFE_CONSULTA_PROTOCOLO
    sessao_db.add_all(
        [
            _endereco(evento, URL_SVRS, uf="SC", autorizador="SVRS"),
            _endereco(consulta, URL_CONSULTA_55),
            _endereco(
                ServicoSefaz.NFE_AUTORIZACAO,
                "https://homologacao.sefaz.invalida/nfce/ws",
                modelo="65",
            ),
            _endereco(evento, URL_EVENTO_65, modelo="65", autorizador="GO"),
            _endereco(consulta, "https://homologacao.sefaz.invalida/nfce/consulta", modelo="65"),
        ]
    )
    await sessao_db.commit()


class Sefaz:
    """Autoriza as notas e responde os eventos com `respostas` (um `cStat`, ou a exceção que derruba o envio)."""

    def __init__(self) -> None:
        self.eventos: list[tuple[str, str]] = []
        self.respostas: list[str | Exception] = []
        self.consultas: list[str] = []
        #: Eventos que a consulta de situação lista, já com o retorno; `None` derruba a consulta.
        self.listados: tuple[str, ...] | None = ()
        self.protocolo = 0

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<enviNFe" in corpo:
            return resposta_homologacao(corpo)
        chave = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo)
        assert chave is not None
        if b"<consSitNFe" in corpo:
            self.consultas.append(url)
            if self.listados is None:
                raise TimeoutError("sem resposta")
            nota = chave.group(1).decode()
            return situacao(nota, protocolo=prot_nfe(nota, "A" * 27 + "="), eventos=self.listados)
        evento = evento_enviado(corpo)
        self.eventos.append((url, evento))
        resposta = self.respostas.pop(0) if self.respostas else "135"
        if isinstance(resposta, Exception):
            raise resposta
        if resposta == "fault":
            return (
                b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
                b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code><soap:Reason>"
                b'<soap:Text xml:lang="pt">erro interno</soap:Text></soap:Reason></soap:Fault></soap:Body>'
                b"</soap:Envelope>"
            )
        self.protocolo += 1
        return retorno_evento(
            chave=chave.group(1).decode(),
            tipo=_tag(evento, "tpEvento"),
            sequencia=int(_tag(evento, "nSeqEvento")),
            cstat=resposta,
            motivo="Evento registrado e vinculado a NF-e"
            if resposta in {"135", "136"}
            else "Rejeicao de teste",
            protocolo=f"3432600000000{self.protocolo:02d}",
        )


@pytest.fixture
def sefaz(transporte_falso) -> Sefaz:
    falsa = Sefaz()
    transporte_falso["impl"] = falsa
    return falsa


def _tag(evento: str, tag: str) -> str:
    return etree.fromstring(evento.encode()).findtext(f".//{{{NS}}}{tag}") or ""


def _tags(no) -> list[tuple[str, str]]:
    return [(etree.QName(filho).localname, filho.text) for filho in no]


def _proc(evento: str, *, sequencia: int = 1, nprot: str = "343260000000099") -> str:
    chave, tipo = _tag(evento, "chNFe"), _tag(evento, "tpEvento")
    return evento + ret_evento(chave, tipo=tipo, sequencia=sequencia, nprot=nprot)


async def _emitida(cliente, tenant, modelo: str, **extra) -> tuple[str, str]:
    corpo = (pedido_nfce if modelo == "nfce" else pedido)(ambiente="homologacao", **extra)
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    return corpo["referencia"], resposta.json()["chave"]


def _pix(**mudar) -> dict:
    base = {"tPag": "17", "vPag_cents": 15050, "dPag": hoje_em_brasilia().isoformat()}
    return {**base, **mudar}


def _econf(*pagamentos: dict, **mudar) -> dict:
    return {
        "tipo": "conciliacao_financeira",
        "idempotencia": referencia(),
        "dados": {"detPag": list(pagamentos) or [_pix()]},
        **mudar,
    }


def _cancelar(protocolo: str, **dados) -> dict:
    return {
        "tipo": "cancelamento_conciliacao",
        "idempotencia": referencia(),
        "dados": {"nProtEvento": protocolo, **dados},
    }


async def _pedir(cliente, tenant, ref: str, corpo: dict, modelo: str = "nfe"):
    return await cliente.post(
        f"/v2/{modelo}/documentos/{ref}/eventos", json=corpo, headers=tenant["cabecalho"]
    )


async def _reconsultar(cliente, tenant, ref: str, corpo: dict, modelo: str = "nfe"):
    return await cliente.post(
        f"/v2/{modelo}/documentos/{ref}/eventos/{corpo['idempotencia']}/reconsultar",
        headers=tenant["cabecalho"],
    )


async def _envelhecer(sessao_db) -> None:
    await sessao_db.execute(
        update(EventoV2).values(created_at=datetime.now(UTC) - timedelta(minutes=11))
    )
    await envelhecer_envios(sessao_db)
    await sessao_db.commit()


# ------------------------------------------------------------------ registro


async def test_conciliacao_da_nfe_vai_a_svrs_com_todos_os_pagamentos(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    cartao = {
        "indPag": "0",
        "tPag": "03",
        "vPag_cents": 5,
        "dPag": "2026-01-31",
        "CNPJPag": CNPJ_LOJA,
        "UFPag": "GO",
        "CNPJIF": CNPJ_LOJA,
        "tBand": "01",
        "cAut": AUTORIZACAO,
        "CNPJReceb": CNPJ_LOJA,
        "UFReceb": "SP",
    }
    outros = _pix(tPag="99", xPag="  Vale troca ", vPag_cents=100)
    corpo = _econf(_pix(indPag="1"), cartao, outros)
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)

    assert resposta.status_code == 201, resposta.text
    saida = resposta.json()
    assert (saida["estado"], saida["sequencia"]) == ("registrado", 1)
    assert saida["prova_evento"]["tpEvento"] == "110750"
    assert re.fullmatch(r"\d{15}", saida["prova_evento"]["nProt"])

    ((url, evento),) = sefaz.eventos
    assert url == URL_SVRS
    raiz = etree.fromstring(evento.encode())
    inf = raiz.find(f"{{{NS}}}infEvento")
    assert inf.attrib["Id"] == f"ID110750{chave}01"
    assert _tag(evento, "cOrgao") == "92"
    detalhe = inf.find(f"{{{NS}}}detEvento")
    assert _tags(detalhe)[:2] == [("descEvento", "ECONF"), ("verAplic", "open_notas_br")]
    hoje = hoje_em_brasilia().isoformat()
    assert [_tags(no) for no in detalhe.findall(f"{{{NS}}}detPag")] == [
        [("indPag", "1"), ("tPag", "17"), ("vPag", "150.50"), ("dPag", hoje)],
        [
            ("indPag", "0"),
            ("tPag", "03"),
            ("vPag", "0.05"),
            ("dPag", "2026-01-31"),
            ("CNPJPag", CNPJ_LOJA),
            ("UFPag", "GO"),
            ("CNPJIF", CNPJ_LOJA),
            ("tBand", "01"),
            ("cAut", AUTORIZACAO),
            ("CNPJReceb", CNPJ_LOJA),
            ("UFReceb", "SP"),
        ],
        [("tPag", "99"), ("xPag", "Vale troca"), ("vPag", "1.00"), ("dPag", hoje)],
    ]
    assert raiz.find("{http://www.w3.org/2000/09/xmldsig#}Signature") is not None

    xml = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos/conciliacao_financeira/1/xml",
        headers=tenant_pronto["cabecalho"],
    )
    assert xml.status_code == 200, xml.text
    validar_xml(xml.content, arquivo="procEventoEConf_v1.00.xsd", versao="econf-1.00")

    # O documento segue autorizado, com a trilha do autor; a autorização do cartão não vai para a trilha.
    documento = await sessao_db.scalar(select(DocumentoV2).where(DocumentoV2.referencia == ref))
    assert documento.estado == "autorizado"
    trilha = (
        await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.nfe.evento")
        )
    ).all()
    assert [linha.detalhe["tipo_evento"] for linha in trilha] == ["110750"]
    assert trilha[0].ator and AUTORIZACAO not in str(trilha[0].detalhe)
    assert AUTORIZACAO not in resposta.text


@pytest.mark.parametrize(("autorizador", "orgao"), [("GO", "52"), ("SVRS", "92"), (None, "52")])
async def test_conciliacao_da_nfce_vai_a_uf_e_o_orgao_segue_quem_a_atende(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db, autorizador, orgao
) -> None:
    await sessao_db.execute(
        update(WebserviceSefaz)
        .where(WebserviceSefaz.url == URL_EVENTO_65)
        .values(autorizador=autorizador)
    )
    await sessao_db.commit()
    ref, _ = await _emitida(cliente, tenant_pronto, "nfce")
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf(), "nfce")
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "registrado"
    ((url, evento),) = sefaz.eventos
    assert (url, _tag(evento, "cOrgao")) == (URL_EVENTO_65, orgao)


async def test_pagamentos_iguais_sao_eventos_diferentes_e_a_repeticao_nao_transmite(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    primeiro, segundo = _econf(), _econf()
    saidas = [await _pedir(cliente, tenant_pronto, ref, c) for c in (primeiro, segundo, primeiro)]
    assert [s.status_code for s in saidas] == [201, 201, 200], [s.text for s in saidas]
    assert [s.json()["sequencia"] for s in saidas] == [1, 2, 1]
    assert saidas[2].json()["ja_existia"] is True
    assert len(sefaz.eventos) == 2

    outro = {**primeiro, "dados": {"detPag": [_pix(vPag_cents=1)]}}
    conflito = await _pedir(cliente, tenant_pronto, ref, outro)
    assert (conflito.status_code, conflito.json()["codigo"]) == (409, "IDEMPOTENCIA_CONFLITO")

    lista = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos", headers=tenant_pronto["cabecalho"]
    )
    assert [item["sequencia"] for item in lista.json()] == [1, 2]


async def test_registrado_sem_vinculo_tambem_e_registro(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    sefaz.respostas = ["136"]
    corpo = _econf()
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert resposta.json()["estado"] == "registrado", resposta.text
    assert resposta.json()["prova_evento"]["cStat"] == "136"
    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (repetido.status_code, repetido.json()["ja_existia"]) == (200, True)
    assert len(sefaz.eventos) == 1
    # Quem recebe não precisa conhecer o código: o contrato diz que é registro e que não se envia de novo.
    descricao = documentos.ProvaEventoOut.model_fields["cStat"].description or ""
    assert "136 também é registrado" in descricao and "não envie o evento de novo" in descricao


async def test_cem_pagamentos_num_evento(cliente, tenant_pronto, enderecos, sefaz) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf(*[_pix()] * 100))
    assert resposta.status_code == 201, resposta.text
    assert sefaz.eventos[0][1].count("<detPag>") == 100
    demais = await _pedir(cliente, tenant_pronto, ref, _econf(*[_pix()] * 101))
    assert demais.status_code == 422
    assert demais.json()["detail"][0]["loc"] == ["body", "dados", "detPag"]


async def test_nota_de_simulacao_so_recebe_evento_de_simulacao(
    cliente, tenant_pronto, sefaz
) -> None:
    # Sem endereço da SVRS nem da UF para eventos: a simulação não precisa de nenhum.
    for modelo, orgao in (("nfe", "92"), ("nfce", "52")):
        corpo = (pedido_nfce if modelo == "nfce" else pedido)()
        emitida = await cliente.post(
            f"/v2/{modelo}/documentos",
            json=corpo,
            headers=cabecalho(tenant_pronto["cabecalho"], corpo),
        )
        assert emitida.status_code == 201, emitida.text
        ref = corpo["referencia"]
        evento = await _pedir(cliente, tenant_pronto, ref, _econf(), modelo)
        assert evento.json()["estado"] == "registrado", evento.text
        protocolo = evento.json()["prova_evento"]["nProt"]
        assert protocolo.startswith("9")
        assert evento.json()["prova_evento"]["xMotivo"].startswith("SIMULACAO:")
        cancelado = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo), modelo)
        assert cancelado.json()["estado"] == "registrado", cancelado.text
        xml = await cliente.get(
            f"/v2/{modelo}/documentos/{ref}/eventos/cancelamento_conciliacao/1/xml",
            headers=tenant_pronto["cabecalho"],
        )
        validar_xml(xml.content, arquivo="procEventoCancEConf_v1.00.xsd", versao="econf-1.00")
        orgaos = etree.fromstring(xml.content).findall(f".//{{{NS}}}cOrgao")
        assert {no.text for no in orgaos} == {orgao}
    assert sefaz.eventos == [] and sefaz.consultas == []


# ------------------------------------------------------------------ cancelamento


async def test_cancelamento_usa_a_sequencia_da_conciliacao_do_protocolo(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    await _pedir(cliente, tenant_pronto, ref, _econf())
    segundo = (await _pedir(cliente, tenant_pronto, ref, _econf())).json()
    protocolo = segundo["prova_evento"]["nProt"]
    resposta = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo))
    assert resposta.status_code == 201, resposta.text
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 2)
    url, evento = sefaz.eventos[-1]
    assert url == URL_SVRS
    raiz = etree.fromstring(evento.encode())
    assert raiz.find(f"{{{NS}}}infEvento").attrib["Id"] == f"ID110751{chave}02"
    assert _tags(raiz.find(f".//{{{NS}}}detEvento")) == [
        ("descEvento", "Cancelamento Conciliação Financeira"),
        ("verAplic", "open_notas_br"),
        ("nProtEvento", protocolo),
    ]
    documento = await sessao_db.scalar(select(DocumentoV2).where(DocumentoV2.referencia == ref))
    assert documento.estado == "autorizado"

    repetido = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo))
    assert (repetido.status_code, repetido.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    )
    assert repetido.json()["detalhes"][0]["regra"] == "3P15-10 (573)"
    assert len(sefaz.eventos) == 3


@pytest.mark.parametrize(
    ("dados", "regra"),
    [
        ({}, "4P15-10 (459)"),
        ({"nSeqEvento": 1}, "4P23-10 (460)"),
    ],
)
async def test_cancelamento_de_protocolo_que_nao_confere(
    cliente, tenant_pronto, enderecos, sefaz, dados, regra
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    await _pedir(cliente, tenant_pronto, ref, _econf())
    resposta = await _pedir(cliente, tenant_pronto, ref, _cancelar("343260000000777", **dados))
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert resposta.json()["detalhes"][0]["regra"] == regra
    assert len(sefaz.eventos) == 1


async def test_cancelamento_com_protocolo_certo_e_sequencia_errada(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    protocolo = (await _pedir(cliente, tenant_pronto, ref, _econf())).json()["prova_evento"][
        "nProt"
    ]
    errada = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo, nSeqEvento=2))
    assert errada.json()["detalhes"][0]["regra"] == "4P23-10 (460)", errada.text
    certa = await _pedir(cliente, tenant_pronto, ref, _cancelar(protocolo, nSeqEvento=1))
    assert certa.json()["estado"] == "registrado", certa.text


async def test_cancelamento_de_conciliacao_de_outro_sistema(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _cancelar("343260000000777", nSeqEvento=7)
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 7)

    # Já cancelada lá: o 573 no primeiro envio encerra o pedido, e a sequência não fica presa.
    sefaz.respostas = ["573"]
    outra = _cancelar("343260000000778", nSeqEvento=8)
    recusada = await _pedir(cliente, tenant_pronto, ref, outra)
    assert recusada.status_code == 201, recusada.text
    assert recusada.json()["estado"] == "rejeitado"
    assert recusada.json()["rejeicao"]["cStat"] == "573"
    assert recusada.json()["sequencia"] is None


# ------------------------------------------------------------------ recusas antes do envio

AMANHA = (hoje_em_brasilia() + timedelta(days=1)).isoformat()


@pytest.mark.parametrize(
    ("mudar", "regra"),
    [
        ({"dPag": AMANHA}, "P26-10 (657)"),
        ({"CNPJPag": "11222333000180", "UFPag": "GO"}, "P28-10 (961)"),
        ({"CNPJPag": CNPJ_LOJA, "UFPag": "GO", "CNPJIF": "0" * 14}, "P30-10 (437)"),
        ({"CNPJReceb": "11222333000180", "UFReceb": "GO"}, "P34-10 (208)"),
        ({"tPag": "99"}, "P24 (leiaute)"),
    ],
)
async def test_regras_da_nt_conferidas_antes_do_envio(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db, mudar, regra
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf(_pix(), _pix(**mudar)))
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert resposta.json()["detalhes"][0]["regra"] == regra
    assert "detPag[2]" in resposta.json()["detail"]
    assert sefaz.eventos == []
    assert (await sessao_db.scalars(select(EventoV2))).all() == []


async def test_cnpj_alfanumerico_nao_cabe_no_xsd(cliente, tenant_pronto, enderecos, sefaz) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    alfa = _pix(CNPJReceb="12ABC34501DE35", UFReceb="GO")
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf(alfa))
    assert (resposta.status_code, resposta.json()["codigo"]) == (
        422,
        "CNPJ_ALFANUMERICO_NAO_ACEITO",
    )
    assert sefaz.eventos == []


@pytest.mark.parametrize(
    "pagamento",
    [
        {"vPag_cents": "15050"},
        {"vPag_cents": 150.5},
        {"dPag": 1767225600},
        {"dPag": "2026-12-01T00:00:00"},
        {"dPag": "2026-02-30"},
        {"dPag": "01/12/2026"},
        {"CNPJPag": CNPJ_LOJA},
        {"UFReceb": "GO"},
        {"cAut": "1"},
        {"CNPJIF": CNPJ_LOJA},
        {"tBand": "01"},
        {"indPag": "2"},
        {"tPag": "1"},
        {"numero_do_cartao": "4111"},
    ],
)
async def test_corpo_fora_da_forma_e_422_na_borda(
    cliente, tenant_pronto, enderecos, sefaz, pagamento
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf(_pix(**pagamento)))
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detail"][0]["loc"][:4] == ["body", "dados", "detPag", 0]
    assert sefaz.eventos == []


async def test_os_outros_eventos_seguem_so_com_texto(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = {"tipo": "cancelamento", "idempotencia": referencia(), "dados": {"justificativa": 15}}
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert resposta.status_code == 422
    erro = resposta.json()["detail"][0]
    assert (erro["loc"], erro["type"]) == (["body", "dados", "justificativa"], "string_type")
    sem_tipo = await _pedir(
        cliente, tenant_pronto, ref, {"idempotencia": referencia(), "dados": {"a": "b"}}
    )
    assert sem_tipo.status_code == 422


async def test_datas_do_evento_contra_as_da_nota() -> None:
    def nota(tp_emis: str):
        return ler_nota(
            f'<NFe xmlns="{NS}"><infNFe><ide><dhEmi>2026-12-10T10:00:00-03:00</dhEmi>'
            f"<tpEmis>{tp_emis}</tpEmis></ide></infNFe></NFe>"
        )

    emissao = datetime(2026, 12, 10, 10, 0, tzinfo=FUSO_BRASILIA)
    autorizada = emissao + timedelta(hours=1)
    cinco = timedelta(minutes=5)
    segundo = timedelta(seconds=1)
    conferir_datas(econf.CONCILIACAO, nota("1"), autorizada_em=autorizada, agora=autorizada - cinco)
    conferir_datas(econf.CONCILIACAO, nota("9"), autorizada_em=autorizada, agora=emissao - cinco)
    conferir_datas(econf.CONCILIACAO, nota("1"), autorizada_em=None, agora=emissao)
    with pytest.raises(ErroDeCliente) as erro:
        conferir_datas(
            econf.CONCILIACAO,
            nota("1"),
            autorizada_em=autorizada,
            agora=autorizada - cinco - segundo,
        )
    assert erro.value.extras["detalhes"][0]["regra"] == "2P13-14 (579)"
    with pytest.raises(ErroDeCliente) as erro:
        conferir_datas(
            econf.CONCILIACAO, nota("9"), autorizada_em=None, agora=emissao - cinco - segundo
        )
    assert erro.value.extras["detalhes"][0]["regra"] == "2P13-10 (577)"


def test_o_dia_do_pagamento_e_o_de_brasilia() -> None:
    #: 02h UTC de 11/12 ainda é 23h de 10/12 em Brasília.
    agora = datetime(2026, 12, 11, 2, 0, tzinfo=UTC)
    econf.conferir_pagamentos([{"tPag": "17", "dPag": "2026-12-10"}], agora=agora)
    with pytest.raises(ErroDeCliente):
        econf.conferir_pagamentos([{"tPag": "17", "dPag": "2026-12-11"}], agora=agora)
    assert DetPagEconfIn(**_pix(dPag="2026-12-10")).dPag == date(2026, 12, 10)


async def test_nota_cancelada_nao_recebe_conciliacao(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    cancelamento = {
        "tipo": "cancelamento",
        "idempotencia": referencia(),
        "dados": {"justificativa": "Cancelamento por erro de digitacao"},
    }
    assert (await _pedir(cliente, tenant_pronto, ref, cancelamento)).status_code == 201
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf())
    assert (resposta.status_code, resposta.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    )
    assert len(sefaz.eventos) == 1


async def test_nota_cancelada_durante_a_espera_nao_transmite(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db, monkeypatch
) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    original = evento_servico.registrar

    async def cancelada_antes(*args, **kwargs):
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.chave == chave)
            .values(codigo_status="CANCELADA")
        )
        await sessao_db.commit()
        return await original(*args, **kwargs)

    monkeypatch.setattr(evento_servico, "registrar", cancelada_antes)
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf())
    assert (resposta.status_code, resposta.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    )
    assert sefaz.eventos == []
    assert (await sessao_db.scalars(select(EventoV2))).all() == []


async def test_sem_endereco_da_svrs_a_conciliacao_da_nfe_nao_escolhe_outro(
    cliente, tenant_pronto, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf())
    assert (resposta.status_code, resposta.json()["codigo"]) == (501, "TRANSMISSAO_NAO_DISPONIVEL")
    assert "SVRS" in resposta.json()["detail"]
    assert sefaz.eventos == []


async def test_a_sequencia_para_em_99(cliente, tenant_pronto, enderecos, sefaz, sessao_db) -> None:
    ref, chave = await _emitida(cliente, tenant_pronto, "nfe")
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    sessao_db.add(
        NfeEvento(
            tenant_id=documento.tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento="110750",
            sequencia=98,
            cstat="135",
            protocolo_evento="343260000000098",
        )
    )
    await sessao_db.commit()
    assert (await _pedir(cliente, tenant_pronto, ref, _econf())).json()["sequencia"] == 99
    cheia = await _pedir(cliente, tenant_pronto, ref, _econf())
    assert (cheia.status_code, cheia.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert "1..99" in cheia.json()["detail"]
    assert len(sefaz.eventos) == 1


# ------------------------------------------------------------------ recusa, queda e repetição


async def test_rejeicao_do_autorizador_nao_gasta_a_sequencia(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    sefaz.respostas = ["240"]
    corpo = _econf()
    recusada = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (recusada.status_code, recusada.json()["estado"]) == (201, "rejeitado")
    assert recusada.json()["rejeicao"]["cStat"] == "240"
    assert (await _pedir(cliente, tenant_pronto, ref, corpo)).json()["estado"] == "rejeitado"
    nova = await _pedir(cliente, tenant_pronto, ref, _econf())
    assert (nova.json()["estado"], nova.json()["sequencia"]) == ("registrado", 1)


@pytest.mark.parametrize("falha", [TimeoutError("sem resposta"), "fault"])
async def test_sem_resposta_a_repeticao_reenvia_o_mesmo_evento(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db, falha
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    sefaz.respostas = [falha]
    corpo = _econf()
    queda = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (queda.status_code, queda.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert queda.json()["pode_ter_sido_processada"] is True
    incerto = await sessao_db.scalar(select(EventoV2))
    assert incerto.estado == "situacao_incerta" and incerto.nfe_evento_id is not None

    # Outro pagamento igual não toma o lugar do que está em dúvida.
    outro = await _pedir(cliente, tenant_pronto, ref, _econf())
    assert outro.json()["sequencia"] == 2, outro.text

    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert repetido.status_code == 201, repetido.text
    assert (repetido.json()["estado"], repetido.json()["sequencia"]) == ("registrado", 1)
    assert sefaz.eventos[2][1] == sefaz.eventos[0][1]


async def test_573_na_repeticao_fecha_com_a_prova_da_consulta(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _econf()
    sefaz.respostas = [TimeoutError("sem resposta"), "573", "573"]
    await _pedir(cliente, tenant_pronto, ref, corpo)
    enviado = sefaz.eventos[0][1]

    # A consulta da UF ainda não lista: segue sem desfecho, e o mesmo conteúdo em outra sequência não serve.
    chave = _tag(enviado, "chNFe")
    outra = enviado.replace(f"ID110750{chave}01", f"ID110750{chave}02").replace(
        "<nSeqEvento>1<", "<nSeqEvento>2<"
    )
    sefaz.listados = (_proc(outra, sequencia=2),)
    duvida = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (duvida.status_code, duvida.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert duvida.json()["pode_ter_sido_processada"] is True

    sefaz.listados = (_proc(enviado),)
    fechado = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert fechado.status_code == 201, fechado.text
    assert fechado.json()["estado"] == "registrado"
    assert fechado.json()["prova_evento"]["nProt"] == "343260000000099"
    assert len({evento for _, evento in sefaz.eventos}) == 1


async def test_recusa_da_repeticao_nao_encerra_a_duvida(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _econf()
    sefaz.respostas = [TimeoutError("sem resposta"), "240"]
    await _pedir(cliente, tenant_pronto, ref, corpo)
    recusa = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (recusa.status_code, recusa.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert recusa.json()["pode_ter_sido_processada"] is True
    assert (recusa.json()["desfecho_pendente"], recusa.json()["cstat"]) == (True, "240")
    evento = await sessao_db.scalar(select(EventoV2))
    assert evento.estado == "situacao_incerta"

    fechado = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert fechado.json()["estado"] == "registrado"
    assert fechado.json()["rejeicao"] is None


async def test_573_no_primeiro_envio_e_sequencia_de_outro_sistema(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _econf()
    sefaz.respostas = ["573"]
    ocupada = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert ocupada.status_code == 201, ocupada.text
    assert ocupada.json()["estado"] == "nao_registrado"
    assert ocupada.json()["rejeicao"]["cStat"] == "573"
    linha = await sessao_db.scalar(select(NfeEvento))
    assert (linha.cstat, linha.xml_evento, linha.reservado_ate) == ("573", None, None)

    seguinte = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert seguinte.status_code == 201, seguinte.text
    assert (seguinte.json()["estado"], seguinte.json()["sequencia"]) == ("registrado", 2)
    assert seguinte.json()["rejeicao"] is None


async def test_registro_sem_prova_no_retorno_fica_sem_desfecho(
    cliente, tenant_pronto, enderecos, sefaz, transporte_falso, sessao_db
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")

    async def sem_protocolo(*, url, corpo, timeout_s):
        bruto = await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)
        return re.sub(
            rb"<nProt>\d+</nProt></infEvento></retEvento>", b"</infEvento></retEvento>", bruto
        )

    transporte_falso["impl"] = sem_protocolo
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf())
    assert (resposta.status_code, resposta.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert "conciliação financeira" in resposta.json()["detail"]
    assert (await sessao_db.scalar(select(EventoV2))).estado == "situacao_incerta"


async def test_dois_pedidos_iguais_ao_mesmo_tempo_enviam_uma_vez(
    cliente, tenant_pronto, enderecos, sefaz, transporte_falso, sessao_db
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _econf()
    sefaz.respostas = [TimeoutError("sem resposta")]
    await _pedir(cliente, tenant_pronto, ref, corpo)
    antes = len(sefaz.eventos)
    no_meio = []

    async def outro_no_meio(*, url, corpo: bytes, timeout_s):
        transporte_falso["impl"] = sefaz
        no_meio.append(await _pedir(cliente, tenant_pronto, ref, repetido))
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    repetido = corpo
    transporte_falso["impl"] = outro_no_meio
    final = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert final.json()["estado"] == "registrado", final.text
    assert (no_meio[0].status_code, no_meio[0].json()["codigo"]) == (
        409,
        "IDEMPOTENCIA_EM_ANDAMENTO",
    )
    assert len(sefaz.eventos) == antes + 1
    assert len((await sessao_db.scalars(select(EventoV2))).all()) == 1


async def test_repeticao_que_nao_saiu_continua_incerta(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db, monkeypatch
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    corpo = _econf()
    sefaz.respostas = [TimeoutError("sem resposta")]
    await _pedir(cliente, tenant_pronto, ref, corpo)
    linha = await sessao_db.scalar(select(EventoV2.nfe_evento_id))

    async def em_andamento(*args, **kwargs):
        raise evento_servico.EventoEmAndamento()

    with monkeypatch.context() as troca:
        troca.setattr(evento_servico, "registrar", em_andamento)
        assert (await _pedir(cliente, tenant_pronto, ref, corpo)).status_code == 409
    gravado = (await sessao_db.execute(select(EventoV2.estado, EventoV2.nfe_evento_id))).one()
    assert tuple(gravado) == ("situacao_incerta", linha)


async def test_dois_pagamentos_ao_mesmo_tempo_saem_em_sequencias_diferentes(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    saidas = await asyncio.gather(
        *(_pedir(cliente, tenant_pronto, ref, _econf()) for _ in range(2))
    )
    assert sorted(s.json()["sequencia"] for s in saidas) == [1, 2], [s.text for s in saidas]


# ------------------------------------------------------------------ reconsulta


async def _incerto(cliente, tenant, sefaz, modelo: str) -> tuple[str, dict]:
    ref, _ = await _emitida(cliente, tenant, modelo)
    sefaz.respostas = [TimeoutError("sem resposta")]
    corpo = _econf()
    assert (await _pedir(cliente, tenant, ref, corpo, modelo)).status_code == 504
    return ref, corpo


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_reconsulta_com_prova_registra(
    cliente, tenant_pronto, enderecos, sefaz, modelo
) -> None:
    ref, corpo = await _incerto(cliente, tenant_pronto, sefaz, modelo)
    sefaz.listados = (_proc(sefaz.eventos[0][1]),)
    resposta = await _reconsultar(cliente, tenant_pronto, ref, corpo, modelo)
    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["estado"], resposta.json()["sequencia"]) == ("registrado", 1)
    assert len(sefaz.eventos) == 1


async def test_a_ausencia_na_consulta_so_prova_quando_a_autoridade_e_a_mesma(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db
) -> None:
    # NFC-e: a UF recebe o evento e responde a consulta.
    ref, corpo = await _incerto(cliente, tenant_pronto, sefaz, "nfce")
    await _envelhecer(sessao_db)
    resposta = await _reconsultar(cliente, tenant_pronto, ref, corpo, "nfce")
    assert resposta.json()["estado"] == "nao_registrado", resposta.text
    # NF-e de Goiás: o evento é da SVRS e a consulta é da UF.
    ref, corpo = await _incerto(cliente, tenant_pronto, sefaz, "nfe")
    await _envelhecer(sessao_db)
    resposta = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert resposta.json()["estado"] == "situacao_incerta", resposta.text
    repetido = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert repetido.json()["estado"] == "registrado"


async def test_nfe_de_uf_atendida_pela_svrs_a_ausencia_prova(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db
) -> None:
    await sessao_db.execute(
        update(WebserviceSefaz)
        .where(WebserviceSefaz.url == URL_CONSULTA_55)
        .values(url="https://homologacao.svrs.invalida/nfe/consulta")
    )
    await sessao_db.commit()
    ref, corpo = await _incerto(cliente, tenant_pronto, sefaz, "nfe")
    await _envelhecer(sessao_db)
    resposta = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert resposta.json()["estado"] == "nao_registrado", resposta.text


async def test_nota_da_svc_ou_sem_endereco_nao_tem_ausencia_provada(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db, monkeypatch
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfce")
    registro = await sessao_db.scalar(select(DocumentoV2).where(DocumentoV2.referencia == ref))
    documento = await sessao_db.scalar(select(FiscalDocument))
    cfg = MODELOS[ModeloV2.NFCE]
    assert (
        await documentos._mesma_autoridade(sessao_db, cfg, registro, documento, econf.CONCILIACAO)
        is True
    )

    async def na_svc(*args, **kwargs):
        return object()

    with monkeypatch.context() as troca:
        troca.setattr(documentos, "_na_svc", na_svc)
        assert (
            await documentos._mesma_autoridade(
                sessao_db, cfg, registro, documento, econf.CONCILIACAO
            )
            is False
        )
    await sessao_db.execute(
        update(WebserviceSefaz).where(WebserviceSefaz.url == URL_EVENTO_65).values(uf="SP")
    )
    assert (
        await documentos._mesma_autoridade(sessao_db, cfg, registro, documento, econf.CONCILIACAO)
        is False
    )


async def test_reconsulta_que_mostra_outro_evento_na_sequencia_libera_o_pedido(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db
) -> None:
    ref, corpo = await _incerto(cliente, tenant_pronto, sefaz, "nfe")
    alheio = sefaz.eventos[0][1].replace("<vPag>150.50<", "<vPag>99.00<")
    sefaz.listados = (_proc(alheio),)
    resposta = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert resposta.json()["estado"] == "nao_registrado", resposta.text
    assert "outro evento do mesmo tipo" in resposta.json()["rejeicao"]["xMotivo"]
    seguinte = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (seguinte.json()["estado"], seguinte.json()["sequencia"]) == ("registrado", 2)


async def test_reconsulta_nao_adota_pagamento_igual_de_outra_sequencia(
    cliente, tenant_pronto, enderecos, sefaz
) -> None:
    ref, corpo = await _incerto(cliente, tenant_pronto, sefaz, "nfe")
    enviado = sefaz.eventos[0][1]
    chave = _tag(enviado, "chNFe")
    outra = enviado.replace(f"ID110750{chave}01", f"ID110750{chave}02").replace(
        "<nSeqEvento>1<", "<nSeqEvento>2<"
    )
    sefaz.listados = (_proc(outra, sequencia=2),)
    resposta = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert resposta.json()["estado"] == "situacao_incerta", resposta.text


async def test_queda_antes_de_reservar_a_linha_nao_adota_evento_alheio(
    cliente, tenant_pronto, enderecos, sefaz, sessao_db
) -> None:
    ref, corpo = await _incerto(cliente, tenant_pronto, sefaz, "nfce")
    enviado = sefaz.eventos[0][1]
    await sessao_db.execute(update(EventoV2).values(nfe_evento_id=None))
    await sessao_db.commit()
    sefaz.listados = (_proc(enviado),)
    resposta = await _reconsultar(cliente, tenant_pronto, ref, corpo, "nfce")
    assert resposta.json()["estado"] == "situacao_incerta", resposta.text


# ------------------------------------------------------------------ isolamento


async def test_conciliacao_de_outro_tenant_e_404(cliente, tenant_pronto, enderecos, sefaz) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    outro = await tenant_com_escopo(cliente)
    resposta = await _pedir(cliente, outro, ref, _econf())
    assert resposta.status_code == 404, resposta.text
    assert sefaz.eventos == []


async def test_aviso_do_evento_registrado(
    cliente, tenant_pronto, enderecos, sefaz, monkeypatch
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    avisos: list[tuple[str, str]] = []
    original = documentos.avisar

    async def anotar(db, tenant, registro, **kwargs):
        avisos.append((kwargs.get("tipo_evento"), kwargs.get("evento")))
        return await original(db, tenant, registro, **kwargs)

    monkeypatch.setattr(documentos, "avisar", anotar)
    await _pedir(cliente, tenant_pronto, ref, _econf())
    sefaz.respostas = ["240"]
    await _pedir(cliente, tenant_pronto, ref, _econf())
    assert avisos == [
        ("evento.registrado", "conciliacao_financeira"),
        ("evento.rejeitado", "conciliacao_financeira"),
    ]


# ------------------------------------------------------------------ autor CPF, SVC e pedidos já gravados


async def test_produtor_rural_assina_a_conciliacao_com_o_cpf(cliente, produtor) -> None:
    corpo = pedido(emitente=_emitente(), serie=SERIE)
    emitida = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(produtor["cabecalho"], corpo)
    )
    assert emitida.status_code == 201, emitida.text
    resposta = await _pedir(cliente, produtor, corpo["referencia"], _econf())
    assert resposta.json()["estado"] == "registrado", resposta.text
    xml = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/conciliacao_financeira/1/xml",
        headers=produtor["cabecalho"],
    )
    validar_xml(xml.content, arquivo="procEventoEConf_v1.00.xsd", versao="econf-1.00")
    inf = etree.fromstring(xml.content).find(f".//{{{NS}}}infEvento")
    assert (inf.findtext(f"{{{NS}}}CPF"), inf.findtext(f"{{{NS}}}CNPJ")) == (CPF, None)


async def test_nota_autorizada_na_svc_concilia_na_svrs(
    cliente, tenant_pronto, enderecos, sefaz, monkeypatch
) -> None:
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")

    async def na_svc(db, registro, documento, uf, servico):
        assert servico != ServicoSefaz.NFE_RECEPCAO_EVENTO, "a SVC não recebe ECONF"

    monkeypatch.setattr(documentos, "_na_svc", na_svc)
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf())
    assert resposta.json()["estado"] == "registrado", resposta.text
    assert sefaz.eventos[0][0] == URL_SVRS


@pytest.mark.parametrize(
    ("cstat", "reserva"),
    [("573", timedelta(minutes=9)), ("573", timedelta(minutes=-1)), ("594", timedelta(minutes=-1))],
)
async def test_quem_perdeu_a_reserva_nao_mexe_na_linha_nem_decide_o_pedido(
    cliente, tenant_pronto, enderecos, sefaz, transporte_falso, sessao_db, cstat, reserva
) -> None:
    """A outra tentativa segue na rede, ou já caiu sem resposta: a linha é dela, e o evento pode estar registrado."""
    ref, _ = await _emitida(cliente, tenant_pronto, "nfe")
    sefaz.respostas = [cstat]
    outro_dono = datetime.now(UTC) + reserva

    async def perde_a_reserva(*, url, corpo, timeout_s):
        await sessao_db.execute(update(NfeEvento).values(reservado_ate=outro_dono))
        await sessao_db.commit()
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = perde_a_reserva
    resposta = await _pedir(cliente, tenant_pronto, ref, _econf())
    # Quem decide é a tentativa que tomou a linha: o pedido segue ligado a ela, e não sai em outra sequência.
    assert (resposta.status_code, resposta.json()["codigo"]) == (
        (504, "AUTORIZADOR_INACESSIVEL") if cstat == "594" else (409, "IDEMPOTENCIA_EM_ANDAMENTO")
    )
    linha = await sessao_db.scalar(select(NfeEvento))
    assert (linha.cstat, linha.reservado_ate) == (None, outro_dono)
    pedido_gravado = (
        await sessao_db.execute(select(EventoV2.estado, EventoV2.nfe_evento_id))
    ).one()
    assert tuple(pedido_gravado) == ("situacao_incerta", linha.id)
    assert linha.xml_evento is not None


@pytest.mark.parametrize(
    "dados",
    [
        {},
        {"justificativa": "Cancelamento por erro de digitacao"},
        {"correcao": "Correcao do endereco do destinatario"},
        {"justificativa": "Troca da nota emitida em duplicidade", "chave_substituta": "5" * 44},
    ],
)
def test_o_hash_dos_eventos_antigos_nao_muda(dados) -> None:
    """O pedido já gravado antes deste lote tem de ser reconhecido na repetição."""
    corpo = {"tipo": "cancelamento", "idempotencia": "ja-gravado", "dados": dados}
    antigo = hash_canonico(documentos.EventoV2In(**corpo).model_dump(mode="json"))
    novo = documentos.EventoNfeV2In(**corpo).model_dump(mode="json", exclude_none=True)
    assert hash_canonico(novo) == antigo
