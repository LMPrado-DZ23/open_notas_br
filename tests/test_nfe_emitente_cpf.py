"""Emitente pessoa física (produtor rural com IE) na NF-e e na NFC-e.

Fontes: NT 2018.001 v1.10 (emitente CPF na NF-e; `sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/`) e
NT 2023.002 v1.00 da NFC-e, "Emitente Pessoa Física (CPF) com Inscrição Estadual - NFC-e" (`sources/oficiais/
nfce-cpf-2026-12-15/`; não confundir com a NT 2023.002 da NF-e, que trata do fim da autorização assíncrona).

O que se prova:

- chave de acesso com o CPF precedido de zeros até 14 posições (NT 2018.001, 2.1; NT 2023.002 da NFC-e, 2.1);
- série 920 a 969 para o CPF com aplicativo próprio (B07, B26-10, C02a-10: rejeição 495) e 000 a 889 para o CNPJ
  (B26-10, rejeição 244; C02-30, rejeição 503); CPF com DV inválido (C02a-20, 401); IE "ISENTO" (C17-30, 554);
- `emit/CPF` no XML, validado no XSD e assinado (os goldens `produtor_rural` e `nfce_produtor_rural`);
- a regra B25-50 (269) compara o emitente da NF complementar pelo CPF com zeros, como está na chave;
- as rotas v1 e v2 recusam o emitente CPF sem cadastro da série (`EMITENTE_CPF_NAO_CADASTRADO`) antes de numerar e
  sem repetir o CPF; a emissão com cadastro e e-CPF está em `tests/test_produtor_rural_rotas.py`.
"""

from __future__ import annotations

import copy
import hashlib
import logging
from pathlib import Path

import pytest
import yaml
from app.certificates.cofre import CertificadoA1
from app.contrato_v2.pedido import PedidoV2In, converter
from app.core.catalogo_erros import ErroDeCliente
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, Invoice
from app.nfe.assinatura import assinar_nfe
from app.nfe.base import ErroDeNFe
from app.nfe.gerador import gerar_nfe
from app.nfe.identidade import (
    Identidade,
    do_xml,
    exigir_certificado_do_cpf,
    tag_do_documento,
)
from app.nfe.pedido import EmitenteIn, PedidoNfeIn, montar_nota
from app.nfe.validacao import validar_xsd
from lxml import etree
from pydantic import ValidationError
from sqlalchemy import func, select

from tests import nfe_conteudo_comum as c
from tests.contrato_v2_comum import cabecalho, pedido
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_nfe_rotas_v1_leiaute import _endpoint_nfce

CPF = c.CPF_PRODUTOR


# `montar_nota` devolve o `ErroDeNFe` do motor como erro de cliente (422), com a mesma mensagem.


def _xml(serie: int, *, modelo: str = "55", **emitente: object) -> bytes:
    corpo = c.produtor_rural() if modelo == "55" else c.nfce_produtor_rural()
    corpo["emitente"].update(emitente)
    return c.gerar(corpo, modelo, numero=1, serie=serie)


def _chave(xml: bytes) -> str:
    return xml.split(b'Id="NFe', 1)[1][:44].decode()


@pytest.mark.parametrize("modelo", ["55", "65"])
def test_chave_traz_o_cpf_com_zeros_e_a_serie(modelo: str) -> None:
    chave = _chave(_xml(920, modelo=modelo))
    assert chave[6:20] == "000" + CPF
    assert chave[20:22] == modelo
    assert chave[22:25] == "920"


@pytest.mark.parametrize("serie", [920, 969])
def test_series_do_emitente_cpf(serie: int) -> None:
    assert f"<serie>{serie}</serie>".encode() in _xml(serie)


@pytest.mark.parametrize("serie", [1, 889, 890, 919, 970, 999])
def test_cpf_fora_de_920_a_969_e_recusado(serie: int) -> None:
    with pytest.raises(ErroDeCliente, match="495"):
        _xml(serie)


@pytest.mark.parametrize("serie", [890, 919, 920, 969, 999])
def test_cnpj_fora_de_000_a_889_e_recusado(serie: int) -> None:
    with pytest.raises(ErroDeCliente, match="244"):
        c.gerar(c.venda_interna(), "55", numero=1, serie=serie)


def test_cnpj_na_ultima_serie_da_faixa_gera() -> None:
    assert b"<serie>889</serie>" in c.gerar(c.venda_interna(), "55", numero=1, serie=889)


def test_cpf_com_digito_errado_e_recusado() -> None:
    with pytest.raises(ErroDeCliente, match="401"):
        _xml(920, cpf=CPF[:-1] + "0")


def test_ie_isento_e_recusada_para_o_emitente_cpf() -> None:
    with pytest.raises(ErroDeCliente, match="554"):
        _xml(920, ie="ISENTO")


def test_cpf_e_cnpj_juntos_no_motor_sao_recusados() -> None:
    """O modelo do pedido já recusa os dois; o motor recusa também (chamada direta do `NotaFiscal`)."""
    corpo = c.produtor_rural()
    convertido = converter(PedidoV2In.model_validate(corpo), modelo_codigo="55")
    nota = c.montar_nota(convertido.pedido, numero=1, serie=920)
    nota.emitente.cnpj = c.EMITENTE["cnpj"]
    with pytest.raises(ErroDeNFe, match="só um"):
        nota.validar()


@pytest.mark.parametrize(
    "documentos",
    [{}, {"cnpj": c.EMITENTE["cnpj"], "cpf": CPF}],
)
def test_pedido_exige_exatamente_um_documento(documentos: dict) -> None:
    emitente = copy.deepcopy(c.EMITENTE)
    emitente.pop("cnpj")
    with pytest.raises(ValidationError, match="exatamente um"):
        EmitenteIn.model_validate({**emitente, **documentos})


def test_identificador_do_pedido_e_o_da_chave() -> None:
    emitente = copy.deepcopy(c.EMITENTE)
    assert EmitenteIn.model_validate(emitente).identificador == c.EMITENTE["cnpj"]
    emitente.pop("cnpj")
    assert EmitenteIn.model_validate({**emitente, "cpf": CPF}).identificador == "000" + CPF


def test_complementar_do_emitente_cpf_referencia_a_propria_nota() -> None:
    """B25-50 (269): o emitente da NF referenciada é comparado pelo CPF com zeros, como está na chave."""
    propria = _chave(_xml(920))
    corpo = c.produtor_rural()
    corpo.update(finNFe="2", NFref=[{"refNFe": propria}])
    assert b"<finNFe>2</finNFe>" in c.gerar(corpo, "55", numero=2, serie=920)
    corpo["NFref"] = [{"refNFe": c.chave(c.EMITENTE["cnpj"], 7)}]
    with pytest.raises(ErroDeCliente) as erro:
        c.gerar(corpo, "55", numero=2, serie=920)
    assert "269" in str(erro.value.extras)


def test_operacao_interestadual_com_o_proprio_cpf_e_aceita() -> None:
    """E12 (772): a regra não dispara quando o destinatário é o próprio emitente; com CPF, pelo CPF com zeros."""
    corpo = c.produtor_rural()
    corpo["destinatario"] = {
        **copy.deepcopy(c.DESTINATARIO),
        "documento": CPF,
        "indIEDest": "1",
        "IE": c.EMITENTE["ie"],
    }
    corpo["idDest"] = "2"
    # Retorno de depósito fechado: a venda com a alíquota interna de 17% cairia na 693.
    corpo["itens"][0]["CFOP"] = "6906"
    assert b"<idDest>2</idDest>" in c.gerar(corpo, "55", numero=3, serie=920)


def test_qrcode_da_nfce_do_emitente_cpf_leva_a_chave_com_o_cpf() -> None:
    xml = _xml(920, modelo="65")
    chave = _chave(xml)
    assert f"?p={chave}|".encode() in xml
    assert chave[6:20] == "000" + CPF


def test_contrato_v1_gera_e_assina_o_emitente_cpf_no_xsd() -> None:
    """O caminho do contrato v1 (sem conteúdo pronto) também escreve `emit/CPF` e a chave com o CPF."""
    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    nota = montar_nota(PedidoNfeIn.model_validate(_emitente_cpf(PEDIDO)), serie=920)
    assinado = assinar_nfe(gerar_nfe(nota), certificado)
    validar_xsd(assinado)
    chave = _chave(assinado)
    assert chave[6:20] == "000" + CPF and chave[22:25] == "920"
    assert f"<emit><CPF>{CPF}</CPF>".encode() in assinado


@pytest.mark.parametrize(
    "identificador",
    ["F-NFCE-NT-2023-002-V1-00-EMITENTE-CPF", "F-INS-nfe-nt-2018-001-v-1-10"],
)
def test_notas_tecnicas_citadas_estao_no_manifesto_com_o_hash(identificador: str) -> None:
    raiz = Path(__file__).resolve().parents[1]
    fontes = yaml.safe_load((raiz / "sources" / "manifest.yaml").read_text(encoding="utf-8"))[
        "fontes"
    ]
    fonte = next(f for f in fontes if f.get("id") == identificador)
    assert hashlib.sha256((raiz / fonte["arquivo"]).read_bytes()).hexdigest() == fonte["sha256"]


# ------------------------------------------------------------------ rotas: recusa antes de numerar


def _emitente_cpf(base: dict) -> dict:
    emitente = {k: v for k, v in base["emitente"].items() if k != "cnpj"}
    return {**base, "emitente": {**emitente, "cpf": CPF}, "serie": 920}


def _recusa(resposta) -> None:
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert corpo["codigo"] == "EMITENTE_CPF_NAO_CADASTRADO"
    assert corpo["retryable"] is False


async def _nada_gravado(sessao_db) -> None:
    sessao_db.expire_all()
    for modelo in (FiscalDocument, Invoice, DocumentoV2):
        assert await sessao_db.scalar(select(func.count()).select_from(modelo)) == 0


NFCE = {
    **PEDIDO,
    "modelo": "65",
    "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
    "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
}


@pytest.mark.parametrize(
    ("rota", "base", "idempotente"),
    [
        ("/v1/nfe/gerar", PEDIDO, False),
        ("/v1/nfe/emitir", PEDIDO, True),
        ("/v1/nfce/gerar", NFCE, False),
        ("/v1/nfce/emitir", NFCE, True),
    ],
)
async def test_rotas_v1_recusam_o_emitente_cpf_sem_gravar(
    cliente, tenant_pronto, sessao_db, rota: str, base: dict, idempotente: bool
) -> None:
    cab = dict(tenant_pronto["cabecalho"])
    if idempotente:
        cab["Idempotency-Key"] = "emitente-cpf-1"
    if rota == "/v1/nfce/emitir":
        await _endpoint_nfce(sessao_db)
    _recusa(await cliente.post(rota, json=_emitente_cpf(base), headers=cab))
    await _nada_gravado(sessao_db)


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_rota_v2_recusa_o_emitente_cpf_sem_gravar(
    cliente, tenant_pronto, sessao_db, modelo: str
) -> None:
    corpo = pedido(emitente=c._produtor(), serie=920)
    if modelo == "nfce":
        corpo["nfce"] = {"url_qrcode": c.URL_QRCODE, "url_consulta": c.URL_CONSULTA}
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    _recusa(resposta)
    await _nada_gravado(sessao_db)


# ------------------------------------------------------------------ CPF fora da resposta e do log

#: CPF com dígito errado: o destinatário é recusado pelo motor, e o valor não pode voltar na mensagem.
CPF_INVALIDO = CPF[:-1] + "0"


def _sem_documento(resposta, caplog, *documentos: str) -> None:
    assert resposta.status_code == 422, resposta.text
    for documento in documentos:
        for forma in (
            documento,
            f"{documento[:3]}.{documento[3:6]}.{documento[6:9]}-{documento[9:]}",
        ):
            assert forma not in resposta.text
            assert forma not in caplog.text


ROTAS_V1 = [
    ("/v1/nfe/gerar", PEDIDO, False),
    ("/v1/nfe/emitir", PEDIDO, True),
    ("/v1/nfce/gerar", NFCE, False),
    ("/v1/nfce/emitir", NFCE, True),
]


@pytest.mark.parametrize(("rota", "base", "idempotente"), ROTAS_V1)
async def test_recusa_v1_nao_repete_o_cpf(
    cliente, tenant_pronto, sessao_db, caplog, rota: str, base: dict, idempotente: bool
) -> None:
    caplog.set_level(logging.DEBUG)
    if rota == "/v1/nfce/emitir":
        await _endpoint_nfce(sessao_db)  # sem endpoint a rota para antes de validar o destinatário
    cab = dict(tenant_pronto["cabecalho"])
    if idempotente:
        cab["Idempotency-Key"] = "emitente-cpf-log"
    emitente = await cliente.post(rota, json=_emitente_cpf(base), headers=cab)
    assert emitente.json()["codigo"] == "EMITENTE_CPF_NAO_CADASTRADO"
    _sem_documento(emitente, caplog, CPF)
    if idempotente:
        cab["Idempotency-Key"] = "destinatario-cpf-log"
    corpo = {**base, "destinatario": {**base["destinatario"], "documento": CPF_INVALIDO}}
    destinatario = await cliente.post(rota, json=corpo, headers=cab)
    assert "destinatario.documento" in destinatario.json()["detail"]
    _sem_documento(destinatario, caplog, CPF_INVALIDO)


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_recusa_v2_nao_repete_o_cpf(cliente, tenant_pronto, caplog, modelo: str) -> None:
    caplog.set_level(logging.DEBUG)
    extra = (
        {"nfce": {"url_qrcode": c.URL_QRCODE, "url_consulta": c.URL_CONSULTA}}
        if modelo == "nfce"
        else {}
    )
    corpo = pedido(emitente=c._produtor(), serie=920, **extra)
    emitente = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert emitente.json()["codigo"] == "EMITENTE_CPF_NAO_CADASTRADO"
    _sem_documento(emitente, caplog, CPF)
    corpo = pedido(**extra)
    corpo["destinatario"]["documento"] = CPF_INVALIDO
    destinatario = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    _sem_documento(destinatario, caplog, CPF_INVALIDO)


def test_motor_nao_repete_o_cpf_do_emitente() -> None:
    with pytest.raises(ErroDeCliente) as erro:
        _xml(920, cpf=CPF_INVALIDO)
    assert CPF_INVALIDO not in str(erro.value)
    assert "emitente.cpf" in str(erro.value)


def test_identidade_nao_mostra_o_documento_no_repr() -> None:
    assert CPF not in repr(Identidade("CPF", CPF))
    assert repr(Identidade("CPF", CPF)) == "Identidade(tipo='CPF')"


def test_xml_sem_emitente_nao_tem_identidade() -> None:
    assert (
        do_xml(etree.fromstring(b'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><emit/></NFe>'))
        is None
    )
    assert do_xml(etree.fromstring(_xml(920))) == Identidade("CPF", CPF)
    assert do_xml(etree.fromstring(c.gerar(c.venda_interna(), "55"))) == Identidade(
        "CNPJ", c.EMITENTE["cnpj"]
    )


def test_inutilizacao_do_cnpj_passa_pela_guarda_do_cpf() -> None:
    from app.nfe.identidade import recusar_inutilizacao_de_cpf

    assert recusar_inutilizacao_de_cpf(object(), 1) is None


def test_guarda_do_e_cpf_nao_se_aplica_ao_cnpj() -> None:
    assert exigir_certificado_do_cpf(object(), None) is None


def test_evento_com_cpf_de_autor_invalido_nao_repete_o_cpf() -> None:
    from app.nfe import evento
    from app.nfe.validacao import ErroValidacaoNFe

    chave = _chave(_xml(920))
    with pytest.raises(ErroValidacaoNFe) as erro:
        evento.cancelamento(
            chave=chave, cnpj=CPF_INVALIDO, protocolo="1" * 15, justificativa="x" * 20, tp_amb="2"
        )
    assert str(erro.value) == ("CPF do autor do evento inválido (dígito verificador ou formato)")
    valido = evento.cancelamento(
        chave=chave, cnpj=CPF, protocolo="1" * 15, justificativa="x" * 20, tp_amb="2"
    )
    assert f"<CPF>{CPF}</CPF>".encode() in evento.montar_evento(valido)


@pytest.mark.parametrize("documento", ["472.514.205-03", "4725142050", "4725142050A"])
def test_documento_invalido_nao_volta_na_mensagem(documento: str) -> None:
    """CPF com pontuação tem 14 posições e caía na mensagem do CNPJ, que repetia o valor."""
    with pytest.raises(ValueError) as erro:
        tag_do_documento(documento, ValueError, "autor")
    assert documento not in str(erro.value)
    assert "autor" in str(erro.value)
