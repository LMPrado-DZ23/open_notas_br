"""Cancelamento da NFC-e pela rota real (`/v2/nfce`): a URL é a do modelo 65, por UF e ambiente, e nunca a do 55.

O catálogo é o da carga (`data/endpoints_nfe_oficial.json` e `data/endpoints_an.json`). O transporte é simulado e
guarda para onde cada envelope iria; nenhum endereço é chamado. O endereço esperado vem do dado extraído da página da
NFC-e (`data/nfe_servicos_oficial.json`), não da linha carregada.

A emissão em produção pelo v2 é bloqueada de propósito (`CAPACIDADE_INDISPONIVEL`, ONB-106): para o cancelamento em
produção, o documento é emitido em homologação e **marcado como de produção no banco** antes do pedido do evento. O
que se prova é a escolha da URL do evento pelo ambiente do documento, não a emissão em produção.

Cancelamento **por substituição** da NFC-e (110112, NT 2018.004) existe no 65 e pede a chave da substituta: o teste
final trava que o pedido sem ela é recusado antes de qualquer envio. O fluxo completo está em
`tests/test_contrato_v2_cancelamento_substituicao.py`.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from lxml import etree
from sqlalchemy import update

from tests.contrato_v2_comum import DESTINATARIO, EMITENTE, cabecalho, pedido_nfce, referencia
from tests.nfe_comum import ecoar, retorno_evento
from tests.test_contrato_v2 import _resposta_homologacao
from tests.test_nfce_epec_sp import URLS_SP
from tests.test_nfe_eventos_endpoints_rotas import catalogo

__all__ = ["catalogo"]

RAIZ = Path(__file__).resolve().parent.parent
NS = "http://www.portalfiscal.inf.br/nfe"
#: UF com tabela própria na página da NFC-e e município (IBGE) dela.
MUNICIPIOS = {
    "AM": "1302603",
    "MS": "5002704",
    "MT": "5103403",
    "PR": "4106902",
    "RS": "4314902",
    "SP": "3550308",
}
AMBIENTES = {"producao": "1", "homologacao": "2"}


def _dado() -> dict:
    return json.loads((RAIZ / "data" / "nfe_servicos_oficial.json").read_text(encoding="utf-8"))


def _url(modelo: str, uf: str, ambiente: str, servico: str) -> str:
    achadas = [
        s["url"]
        for s in _dado()["servicos"]
        if s["modelo"] == modelo
        and s["autorizador"] == uf
        and s["ambiente"] == ambiente
        and s["servico"] == servico
    ]
    assert len(achadas) == 1, (modelo, uf, ambiente, servico)
    return achadas[0]


@pytest.fixture
def envios(transporte_falso):
    """(tipo de envelope, URL) de tudo que a emissão e o evento mandariam; autoriza e registra o evento."""
    registrados: list[tuple[str, str]] = []

    async def sefaz(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<enviNFe" in corpo:
            registrados.append(("autorizacao", url))
            tp_amb = etree.fromstring(corpo).findtext(f".//{{{NS}}}ide/{{{NS}}}tpAmb")
            return _resposta_homologacao(corpo, tp_amb=tp_amb or "2")
        registrados.append(("evento", url))
        chave = re.search(rb"<chNFe>(\d{44})</chNFe>", corpo)
        assert chave is not None
        return ecoar(retorno_evento(chave=chave.group(1).decode()), corpo)

    transporte_falso["impl"] = sefaz
    return registrados


def _pedido(uf: str, ambiente: str) -> dict:
    emitente = copy.deepcopy(EMITENTE)
    emitente.update({"uf": uf, "codigo_municipio": MUNICIPIOS[uf]})
    destinatario = copy.deepcopy(DESTINATARIO)  # operação interna: mesma UF do emitente (idDest 1)
    destinatario.update({"uf": uf, "codigo_municipio": MUNICIPIOS[uf]})
    corpo = pedido_nfce(ambiente=ambiente, emitente=emitente, destinatario=destinatario)
    if uf == "SP":
        # Em SP o registry do QR Code só aceita as URLs da página oficial da SEFAZ-SP.
        corpo["nfce"] = dict(URLS_SP)
    elif uf == "AM":
        # A linha do AM no Portal Nacional não é utilizável (endereço sem esquema): vale a URL do pedido.
        corpo["nfce"] = {
            "url_qrcode": "https://nfce.example.invalid/qrcode",
            "url_consulta": "www.sefaz.am.gov.br/nfce/consulta",
        }
    else:
        # As demais UFs: o motor preenche as URLs pela fonte oficial vigente.
        corpo["nfce"] = {}
    return corpo


@pytest.mark.parametrize("ambiente", AMBIENTES)
@pytest.mark.parametrize("uf", sorted(MUNICIPIOS))
async def test_cancelamento_da_nfce_vai_ao_evento_do_modelo_65_e_nunca_ao_do_55(
    uf, ambiente, cliente, sessao_db, tenant_pronto, catalogo, envios
) -> None:
    corpo = _pedido(uf, "homologacao")
    emitida = await cliente.post(
        "/v2/nfce/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert emitida.status_code == 201, emitida.text
    assert emitida.json()["estado"] == "autorizado"

    if ambiente == "producao":
        await sessao_db.execute(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == corpo["referencia"])
            .values(ambiente="producao")
        )
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.chave == emitida.json()["chave"])
            .values(ambiente="producao")
        )
        await sessao_db.commit()

    cancelamento = await cliente.post(
        f"/v2/nfce/documentos/{corpo['referencia']}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": referencia(),
            "dados": {"justificativa": "Consumidor desistiu da compra no caixa"},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert cancelamento.status_code == 201, cancelamento.text
    assert cancelamento.json()["estado"] == "registrado"

    codigo = AMBIENTES[ambiente]
    evento_65 = _url("65", uf, codigo, "RecepcaoEvento")
    evento_55 = _url("55", uf, codigo, "RecepcaoEvento")
    assert evento_65 != evento_55, "este teste só prova o que importa onde os dois modelos divergem"
    assert envios == [
        ("autorizacao", _url("65", uf, "2", "NFeAutorizacao")),
        ("evento", evento_65),
    ]
    assert evento_55 not in [url for _, url in envios]


async def test_cancelamento_por_substituicao_sem_chave_substituta_e_recusado_sem_envio(
    cliente, tenant_pronto, catalogo, envios
) -> None:
    """O 65 tem o 110112 (NT 2018.004), mas sem `dados.chave_substituta` nada é gravado nem enviado."""
    corpo = _pedido("SP", "homologacao")
    await cliente.post(
        "/v2/nfce/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    resposta = await cliente.post(
        f"/v2/nfce/documentos/{corpo['referencia']}/eventos",
        json={
            "tipo": "cancelamento_substituicao",
            "idempotencia": referencia(),
            "dados": {"justificativa": "Cancelamento por substituicao da NFC-e"},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert "chave_substituta" in resposta.json()["detail"]
    assert [tipo for tipo, _ in envios] == ["autorizacao"]
