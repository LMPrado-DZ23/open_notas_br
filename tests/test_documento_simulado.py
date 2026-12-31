"""A ação sobre documento de simulação não sai pelo transporte real, por nenhuma rota nem serviço (ONB-070).

Dois inventários, que reprovam o que nascer sem classificação:

- `ROTAS`: toda rota do `/v1` que recebe a chave e tem transporte, com o que acontece ao documento simulado. São chamadas
  de verdade, com as dependências de produção; `Rede` fica no lugar da conexão com o certificado;
- `MENSAGENS`: todo serviço SOAP do registro, com o que a mensagem dele diz sobre o documento.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from app.contrato_v2.documento_simulado import Assunto, ler_assunto
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.resiliencia import (
    RegistroCircuitos,
    executar,
    marcar_resposta_simulada,
    registro_padrao,
)
from app.core.servicos_soap import SERVICOS, ServicoSoap
from app.danfe.marca_dagua import SituacaoImpressa
from app.danfe.situacao import situacao_do_documento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nfe.base import digito_verificador
from app.nfe.soap import envelopar
from app.nfe.transporte_tenant import TransporteDoTenant
from sqlalchemy import delete, select, update

from tests.documentos_simulados import (
    Emitido,
    cadastrar_todos_os_enderecos,
    emitir_simulado,
    instalar_rede,
)
from tests.nfe_comum import tenant_com_escopo
from tests.seguranca_rotas import CASOS
from tests.test_contrato_v2_cancelamento_substituicao import _gravar_substituta
from tests.test_transporte_inventario import CONHECIDAS, _dependencias, _rotas_do_app

APP = Path(__file__).resolve().parents[1] / "app"

#: O simulador do modelo registra o evento, como no `/v2`.
SIMULADO = "simulado"
#: Consulta de documento autorizado: recusa antes da rede, com a rota do `/v2` que tem a situação.
RECUSADO = "recusado"
#: O corpo do caso não chega ao envio: uma regra do evento, ou a falta do documento recebido, recusa antes. Quando
#: chega, passa pelo mesmo ponto das outras (`MENSAGENS`).
LOCAL = "local"

ROTAS: dict[str, dict[str, str]] = {
    "nfe": {
        "GET /nfe/{chave}/situacao": RECUSADO,
        "POST /nfe/{chave}/reconciliar": LOCAL,
        "POST /nfe/{chave}/carta-correcao": SIMULADO,
        "POST /nfe/{chave}/eventos-rtc": SIMULADO,
        "POST /nfe/{chave}/manifestar": SIMULADO,
        "POST /nfe/{chave}/cancelar": SIMULADO,
    },
    "nfce": {
        "GET /nfce/{chave}/situacao": RECUSADO,
        "POST /nfce/{chave}/reconciliar": LOCAL,
        "POST /nfce/{chave}/regularizacao": LOCAL,
        "POST /nfce/{chave}/cancelamento-substituicao": LOCAL,
        "POST /nfce/{chave}/cancelamento": SIMULADO,
        "POST /contingencia/{chave}/transmitir": LOCAL,
        "POST /contingencia/{chave}/epec": LOCAL,
    },
    "cte": {
        "GET /transportes/consulta": RECUSADO,
        "POST /transportes/cte/{chave}/registro-multimodal": LOCAL,
        "POST /transportes/cte/{chave}/desacordo": LOCAL,
        "POST /transportes/cte/{chave}/desacordo/cancelar": LOCAL,
        "POST /transportes/cte/{chave}/insucesso-entrega": SIMULADO,
        "POST /transportes/cte/{chave}/insucesso-entrega/cancelar": SIMULADO,
        "POST /transportes/cte/{chave}/comprovante-entrega": SIMULADO,
        "POST /transportes/cte/{chave}/comprovante-entrega/cancelar": SIMULADO,
        "POST /transportes/cte/{chave}/cancelar": SIMULADO,
    },
    "cte-simplificado": {"POST /transportes/cte/{chave}/carta-correcao": SIMULADO},
    "cteos": {
        "GET /transportes/consulta": RECUSADO,
        "POST /transportes/cte-os/{chave}/desacordo": LOCAL,
        "POST /transportes/cte-os/{chave}/desacordo/cancelar": LOCAL,
        "POST /transportes/cte-os/{chave}/carta-correcao": SIMULADO,
        "POST /transportes/cte-os/{chave}/cancelar": LOCAL,
    },
    "mdfe": {
        "GET /transportes/consulta": RECUSADO,
        "POST /transportes/mdfe/{chave}/confirmacao-servico": LOCAL,
        "POST /transportes/mdfe/{chave}/pagamento-operacao": LOCAL,
        "POST /transportes/mdfe/{chave}/alteracao-pagamento": SIMULADO,
        "POST /transportes/mdfe/{chave}/condutores": SIMULADO,
        "POST /transportes/mdfe/{chave}/dfe": SIMULADO,
        "POST /transportes/mdfe/{chave}/cancelar": SIMULADO,
        "POST /transportes/mdfe/{chave}/encerrar": LOCAL,
    },
    **{
        modelo: {
            f"POST /{modelo}/{{chave}}/consultar": RECUSADO,
            f"POST /{modelo}/{{chave}}/vincular-pagamento": SIMULADO,
            f"POST /{modelo}/{{chave}}/cancelar-vinculacao": SIMULADO,
            f"POST /{modelo}/{{chave}}/cancelar": SIMULADO,
        }
        for modelo in ("nfcom", "nfag", "nfgas")
    },
    **{
        modelo: {
            f"POST /{modelo}/{{chave}}/consultar": RECUSADO,
            f"POST /{modelo}/{{chave}}/cancelar": SIMULADO,
        }
        for modelo in ("nf3e", "dce")
    },
    **{
        modelo: {
            f"POST /{modelo}/{{chave}}/consultar": RECUSADO,
            f"POST /{modelo}/{{chave}}/eventos": SIMULADO,
        }
        for modelo in ("bpe", "bpe-tm", "bpe-ta")
    },
}
_BASE = "5226121122233300018155001000000095100000095"
NFE_CITADA = _BASE + digito_verificador(_BASE)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


def test_toda_rota_da_v1_sobre_documento_com_transporte_esta_classificada() -> None:
    com_transporte = {
        f"{metodo} {rota.path}"
        for rota in _rotas_do_app()
        for metodo in rota.methods
        if not rota.endpoint.__module__.startswith("app.api.v2")
        and ("{chave}" in rota.path or "chave" in {q.name for q in rota.dependant.query_params})
        and any(funcao in CONHECIDAS for funcao in _dependencias(rota.dependant))
    }
    assert com_transporte == {rota for rotas in ROTAS.values() for rota in rotas}


async def _chamar(
    cliente: Any, emitido: Emitido, rota: str, protocolos: dict[str, str | None]
) -> Any:
    metodo, caminho = rota.split()
    caso = CASOS[f"{metodo} /v1{caminho}"]
    corpo = {**caso.json} if caso.json is not None else None
    campo = next((c for c in corpo or {} if c.startswith("protocolo")), None)
    if corpo is not None and campo and protocolos["ultimo"]:
        corpo[campo] = protocolos["ultimo"]
    if corpo is not None and caminho.endswith("-entrega"):
        corpo["chaves_nfe"] = [NFE_CITADA]
    params = dict(caso.params)
    if caminho == "/transportes/consulta":
        params |= {"documento": emitido.modelo, "chave": emitido.chave}
    return await cliente.request(
        metodo,
        f"/v1{caminho.replace('{chave}', emitido.chave)}",
        json=corpo,
        params=params,
        headers={**emitido.cabecalho, **caso.cabecalhos},
    )


async def _registro_diz(sessao: Any, referencia: str, ambiente: str) -> None:
    await sessao.execute(
        update(DocumentoV2).where(DocumentoV2.referencia == referencia).values(ambiente=ambiente)
    )
    await sessao.commit()


@pytest.mark.parametrize("modelo", ROTAS)
async def test_onb_070_nenhuma_rota_leva_o_documento_simulado_ao_transporte_real(
    modelo, cliente, sessao_db, app_teste, monkeypatch, tenant_pronto
) -> None:
    extra = {"chaves_documentos": [NFE_CITADA]} if modelo == "cte" else {}
    doc = await emitir_simulado(modelo, cliente, sessao_db, tenant_pronto, **extra)
    await cadastrar_todos_os_enderecos(sessao_db)
    rede = instalar_rede(app_teste, monkeypatch)
    protocolos: dict[str, str | None] = {"ultimo": None}
    for rota, desfecho in ROTAS[modelo].items():
        if desfecho == RECUSADO:
            # O mesmo documento e o mesmo pedido: só o registro muda, e é ele quem decide.
            await _registro_diz(sessao_db, doc.referencia, "homologacao")
            do_real = await _chamar(cliente, doc, rota, protocolos)
            assert do_real.status_code == 504
            assert "simulada" not in do_real.json()
            assert rede.envios, rota
            rede.envios.clear()
            registro_padrao.resetar()
            await _registro_diz(sessao_db, doc.referencia, "simulacao")
        resposta = await _chamar(cliente, doc, rota, protocolos)
        dados = resposta.json()
        assert rede.envios == [], rota
        # Toda resposta diz que o documento é de simulação, a de erro também.
        assert dados["simulada"] is True, (rota, resposta.text)
        if desfecho == SIMULADO:
            assert resposta.status_code == 200, (rota, resposta.text)
            assert "SIMULACAO:" in resposta.text, (rota, resposta.text)
            protocolos["ultimo"] = dados.get("protocolo")
        elif desfecho == RECUSADO:
            assert (resposta.status_code, dados["codigo"]) == (409, "DOCUMENTO_DE_SIMULACAO"), rota
            assert f"GET /v2/{modelo}/documentos/{doc.referencia}" in dados["proxima_acao"]
            assert dados["pode_ter_sido_processada"] is False
        else:
            assert resposta.status_code in (404, 409, 422), (rota, resposta.text)
            assert dados["codigo"] != "DOCUMENTO_DE_SIMULACAO", rota


@pytest.mark.parametrize("substituta", ["simulada", "real"])
async def test_onb_070_a_nfce_simulada_so_e_cancelada_por_substituta_simulada(
    substituta, cliente, sessao_db, app_teste, monkeypatch, tenant_pronto
) -> None:
    doc = await emitir_simulado("nfce", cliente, sessao_db, tenant_pronto)
    outra = await _gravar_substituta(sessao_db, doc.chave)
    # O XML copiado traz o protocolo do simulador nos dois casos: é o registro que diz o que a substituta é.
    await _registrar(sessao_db, outra, "simulacao" if substituta == "simulada" else "homologacao")
    await cadastrar_todos_os_enderecos(sessao_db)
    rede = instalar_rede(app_teste, monkeypatch)
    resposta = await cliente.post(
        f"/v1/nfce/{doc.chave}/cancelamento-substituicao",
        json={"justificativa": "Nota substituida por outra emitida", "chave_substituta": outra},
        headers=doc.cabecalho,
    )
    assert rede.envios == []
    if substituta == "simulada":
        assert resposta.status_code == 201 and "SIMULACAO:" in resposta.text, resposta.text
        assert resposta.json()["simulada"] is True
    else:
        assert resposta.json()["codigo"] == "DOCUMENTO_DE_SIMULACAO", resposta.text
        # Nada saiu: a recusa não deixa pedido de evento esperando desfecho.
        assert (await sessao_db.scalars(select(NfeEvento))).all() == []


async def _registrar(sessao: Any, chave: str, ambiente: str) -> None:
    documento = (
        await sessao.scalars(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).one()
    sessao.add(
        DocumentoV2(
            tenant_id=documento.tenant_id,
            modelo="nfce",
            referencia=f"registro-{chave[25:34]}",
            hash_pedido="0" * 64,
            ambiente=ambiente,
            estado="autorizado",
            calculo={},
            fiscal_document_id=documento.id,
        )
    )
    await sessao.commit()


@pytest.mark.parametrize("modelo", ROTAS)
async def test_onb_070_o_evento_do_documento_real_segue_ao_autorizador(
    modelo, cliente, sessao_db, app_teste, monkeypatch, tenant_pronto
) -> None:
    """O mesmo documento, com o registro em homologação: o pedido sai pelo transporte real, uma vez, com a chave dele."""
    doc = await emitir_simulado(modelo, cliente, sessao_db, tenant_pronto)
    await _registro_diz(sessao_db, doc.referencia, "homologacao")
    await cadastrar_todos_os_enderecos(sessao_db)
    rede = instalar_rede(app_teste, monkeypatch)
    (rota, *_) = [
        r
        for r, d in ROTAS[modelo].items()
        if d == SIMULADO
        and r.split("/{chave}/")[1] in ("cancelar", "cancelamento", "eventos", "carta-correcao")
    ]
    resposta = await _chamar(cliente, doc, rota, {"ultimo": None})
    assert resposta.status_code == 504, resposta.text
    assert "simulada" not in resposta.json()
    ((_, corpo),) = rede.envios
    assert ler_assunto(corpo).chave == doc.chave


# ---------------------------------------------------------------------------- o ponto único

CHAVE = "35261211222333000181550010000000011000000019"
OUTRA = "35261211222333000181550010000000021000000024"
EVENTO, CONSULTA, DOCUMENTO, SEM_DOCUMENTO = "evento", "consulta", "documento", "sem documento"

#: Serviço do registro: o que a mensagem dele diz sobre um documento. Serviço novo reprova até entrar aqui.
MENSAGENS: dict[str, str] = {
    "nfe.autorizacao": DOCUMENTO,
    "nfe.ret_autorizacao": SEM_DOCUMENTO,
    "nfe.inutilizacao": SEM_DOCUMENTO,
    "nfe.distribuicao_dfe": CONSULTA,
    "cteos.recepcao": DOCUMENTO,
    "ctesimp.recepcao": DOCUMENTO,
    "cte.distribuicao_dfe": SEM_DOCUMENTO,
    "mdfe.distribuicao_dfe": SEM_DOCUMENTO,
    "mdfe.consulta_nao_encerrados": SEM_DOCUMENTO,
    "nfe.consulta_protocolo": CONSULTA,
    "nfcom.status_servico": SEM_DOCUMENTO,
    "bpe.recepcao": DOCUMENTO,
    "bpe.recepcao_tm": DOCUMENTO,
    "bpe.recepcao_ta": DOCUMENTO,
    "dce.autorizacao": DOCUMENTO,
    **{f"{m}.recepcao": DOCUMENTO for m in ("nfcom", "nfag", "nfgas")},
    **{f"{m}.recepcao_sinc": DOCUMENTO for m in ("cte", "mdfe", "nf3e")},
    **{
        f"{m}.consulta": CONSULTA
        for m in ("cte", "mdfe", "bpe", "nfcom", "nfag", "nfgas", "nf3e", "dce")
    },
    **{
        f"{m}.recepcao_evento": EVENTO
        for m in ("nfe", "cte", "mdfe", "bpe", "nfcom", "nfag", "nfgas", "nf3e", "dce")
    },
    **{
        f"{m}.status": SEM_DOCUMENTO
        for m in ("nfe", "cte", "mdfe", "bpe", "nfag", "nfgas", "nf3e", "dce")
    },
}


def _mensagem(servico: ServicoSoap, tipo: str, *, chave: str = CHAVE, tp_amb: str = "2") -> bytes:
    ns = str(servico.retorno_fiscal).partition("}")[0].removeprefix("{")
    ambiente = f"<tpAmb>{tp_amb}</tpAmb>"
    corpo = {
        EVENTO: f'<evento><infEvento Id="ID110111{chave}001">{ambiente}<chDoc>{chave}</chDoc>'
        "</infEvento></evento>",
        CONSULTA: f"<consSitDoc>{ambiente}<chDoc>{chave}</chDoc></consSitDoc>",
        DOCUMENTO: f'<Doc><infDoc Id="Doc{chave}"><ide>{ambiente}</ide></infDoc></Doc>',
        SEM_DOCUMENTO: f"<consStat>{ambiente}</consStat>",
    }[tipo]
    return envelopar(f'<raiz xmlns="{ns}">{corpo}</raiz>'.encode(), servico)


def test_todo_servico_soap_diz_se_trata_de_um_documento() -> None:
    assert {s.nome for s in SERVICOS} == set(MENSAGENS)


@pytest.mark.parametrize("servico", SERVICOS, ids=lambda s: s.nome)
def test_o_assunto_e_lido_do_envelope_de_cada_servico(servico) -> None:
    tipo = MENSAGENS[servico.nome]
    assunto = ler_assunto(_mensagem(servico, tipo))
    esperado = Assunto(CHAVE, consulta=tipo == CONSULTA, ambiente="2")
    assert assunto == (None if tipo == SEM_DOCUMENTO else esperado)


(NFE_CONSULTA,) = [s for s in SERVICOS if s.nome == "nfe.consulta_protocolo"]
(NFE_AUTORIZACAO,) = [s for s in SERVICOS if s.nome == "nfe.autorizacao"]
(NFE_EVENTO,) = [s for s in SERVICOS if s.nome == "nfe.recepcao_evento"]


def _nfe(miolo: str) -> bytes:
    xml = f'<raiz xmlns="http://www.portalfiscal.inf.br/nfe">{miolo}</raiz>'
    return envelopar(xml.encode(), NFE_AUTORIZACAO)


@pytest.mark.parametrize(
    ("corpo", "esperado"),
    [
        (b"nao e xml", None),
        (b"<a><b/></a>", None),
        (_nfe("<infEvento><tpAmb>2</tpAmb><CNPJ>1</CNPJ></infEvento>"), None),
        (_nfe("<consSitNFe><chNFe>123</chNFe></consSitNFe>"), None),
        # A nota citada não é o assunto, e o grupo de substituição sem chave não diz nada.
        (
            _nfe(
                f'<infNFe Id="NFe{CHAVE}"><NFref><refNFe>{OUTRA}</refNFe></NFref><gSub><mot>1</mot></gSub></infNFe>'
            ),
            Assunto(CHAVE),
        ),
        (
            _nfe(f'<infNFe Id="NFe{CHAVE}"><gSub><chNFe>{OUTRA}</chNFe></gSub></infNFe>'),
            Assunto(CHAVE, substituicao=OUTRA),
        ),
        # O documento é o do primeiro `Id`: o que vem depois está dentro dele ou o acompanha.
        (_nfe(f'<infNFe Id="NFe{CHAVE}"/><infNFe Id="NFe{OUTRA}"/>'), Assunto(CHAVE)),
        (
            _nfe(
                f"<infEvento><chNFe>{CHAVE}</chNFe><detEvento><chNFeRef>{OUTRA}</chNFeRef></detEvento></infEvento>"
            ),
            Assunto(CHAVE, substituicao=OUTRA),
        ),
    ],
)
def test_o_assunto_so_e_o_documento_de_que_a_mensagem_trata(corpo, esperado) -> None:
    assert ler_assunto(corpo) == esperado


async def _enviar(sessao: Any, tenant_id: Any, corpo: bytes) -> bytes:
    return await TransporteDoTenant(sessao, tenant_id).enviar(
        url="https://autorizador.invalid", corpo=corpo, timeout_s=1
    )


async def test_onb_070_quem_decide_e_o_registro_do_documento(
    cliente, sessao_db, app_teste, monkeypatch, tenant_pronto
) -> None:
    doc = await emitir_simulado("nfe", cliente, sessao_db, tenant_pronto)
    rede = instalar_rede(app_teste, monkeypatch)

    async def eco(corpo: bytes) -> bytes:
        return corpo

    rede.resposta = eco
    documento = (
        await sessao_db.scalars(select(FiscalDocument).where(FiscalDocument.chave == doc.chave))
    ).one()
    dono = documento.tenant_id
    # Chave que o motor não tem: segue sem mudança de um byte.
    desconhecida = _mensagem(NFE_CONSULTA, CONSULTA)
    assert await _enviar(sessao_db, dono, desconhecida) == desconhecida
    # A do documento simulado de outra empresa é desconhecida aqui.
    outra = await tenant_com_escopo(cliente)
    dela = _mensagem(NFE_CONSULTA, CONSULTA, chave=doc.chave)
    assert await _enviar(sessao_db, outra["tenant"]["id"], dela) == dela
    rede.envios.clear()

    # Produção informada no pedido não tira o documento da simulação.
    with pytest.raises(ErroDeCliente) as recusa:
        await _enviar(sessao_db, dono, _mensagem(NFE_EVENTO, EVENTO, chave=doc.chave, tp_amb="1"))
    assert recusa.value.codigo is CodigoErro.DOCUMENTO_DE_SIMULACAO
    # Sem o registro do /v2, vale o protocolo gravado.
    await sessao_db.execute(delete(DocumentoV2).where(DocumentoV2.referencia == doc.referencia))
    with pytest.raises(ErroDeCliente) as recusa:
        await _enviar(sessao_db, dono, dela)
    assert recusa.value.extras["proxima_acao"] == (
        "a situação do documento simulado é a que está gravada aqui"
    )
    assert rede.envios == []


async def test_onb_070_a_consulta_do_simulado_sem_autorizacao_e_do_simulador(
    cliente, sessao_db, app_teste, monkeypatch, tenant_pronto
) -> None:
    doc = await emitir_simulado("nfe", cliente, sessao_db, tenant_pronto)
    rede = instalar_rede(app_teste, monkeypatch)
    dono = await sessao_db.scalar(
        select(FiscalDocument.tenant_id).where(FiscalDocument.chave == doc.chave)
    )
    await sessao_db.execute(
        update(FiscalDocument).where(FiscalDocument.chave == doc.chave).values(xml_autorizado=None)
    )
    # O assunto é relido do banco: a recusa valia para o documento autorizado.
    sessao_db.expire_all()
    registro, avisos = RegistroCircuitos(), []

    async def avisar(chave: str, *_: Any, **__: Any) -> None:
        avisos.append(chave)

    registro.observador = avisar
    consulta = _mensagem(NFE_CONSULTA, CONSULTA, chave=doc.chave)
    retorno = await executar(registro, "sefaz", lambda: _enviar(sessao_db, dono, consulta))
    assert b"<cStat>217</cStat>" in retorno
    assert avisos == []
    assert rede.envios == []


async def test_onb_070_a_resposta_do_simulador_nao_conta_no_circuito_do_autorizador() -> None:
    registro = RegistroCircuitos(limite_falhas=2)
    avisos: list[str] = []

    async def avisar(chave: str, *_: Any) -> None:
        avisos.append(chave)

    async def cai() -> None:
        raise ConnectionError

    async def simulada() -> str:
        marcar_resposta_simulada()
        return "ok"

    async def falhar() -> None:
        with pytest.raises(ConnectionError):
            await executar(registro, "sefaz", cai)

    await falhar()
    registro.observador = avisar
    assert await executar(registro, "sefaz", simulada) == "ok"
    assert avisos == []
    marcar_resposta_simulada()  # fora de uma chamada não há o que marcar

    async def com_outra_dentro() -> str:
        await executar(registro, "municipio", simulada)
        return await simulada()

    assert await executar(registro, "sefaz", com_outra_dentro) == "ok"
    assert avisos == []
    await falhar()
    assert registro.estados()["sefaz"] == "aberto"


async def test_onb_070_substituta_de_simulacao_nao_marca_o_impresso_da_nota_real(
    cliente, sessao_db, tenant_pronto
) -> None:
    original = await emitir_simulado("cte", cliente, sessao_db, tenant_pronto)
    troca = await emitir_simulado("cte", cliente, sessao_db, tenant_pronto)
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.chave == troca.chave)
        .values(xml_assinado=f"<CTe><infCteSub><chCte>{original.chave}</chCte></infCteSub></CTe>")
    )
    await sessao_db.commit()

    async def situacao() -> SituacaoImpressa:
        sessao_db.expire_all()
        documento = (
            await sessao_db.scalars(
                select(FiscalDocument).where(FiscalDocument.chave == original.chave)
            )
        ).one()
        return await situacao_do_documento(sessao_db, documento)

    assert await situacao() is SituacaoImpressa.SUBSTITUIDA
    await _registro_diz(sessao_db, original.referencia, "homologacao")
    assert await situacao() is SituacaoImpressa.VIGENTE


# ---------------------------------------------------------------------------- a NFS-e, que não usa a chave

MONTADORES = {
    "TransporteAbrasfDoTenant",
    "_cliente_da_reconciliacao",
    "cliente_do_danfse",
    "SefinNacionalClient",
    "cliente_sefin",
    "montar_driver",
}
DECISAO = {"adapter_da_nota", "nota_simulada", "transporte_da_nota"}
#: Funções que montam cliente da SEFIN ou driver do município sem perguntar a `app.nfse.simulada`, e por quê.
SEM_DECISAO_PROPRIA = {
    "api/v1/emissoes.py:obter_transporte_municipal": "dependência da rota: o serviço decide com a fatura",
    "nfse/factory.py:cliente_sefin": "monta o cliente; quem chama é que decide, e está neste inventário",
    "nfse/factory.py:cliente_do_danfse": "monta o cliente; quem chama é que decide, e está neste inventário",
    "nfse/servico.py:_cliente_da_reconciliacao": "recebe o adaptador que o serviço já decidiu",
    "nfse/emissao_municipal.py:emitir": "recebe o transporte de `servico.emitir`",
    "nfse/emissao_municipal.py:reenviar": "recebe o transporte de `servico._retomar`",
    "nfse/emissao_municipal.py:consultar_e_concluir": "recebe o de `servico._consultar_e_concluir`",
    "nfse/emissao_municipal.py:reconciliar_confirmacao": "recebe o de `servico._consultar_e_concluir`",
    "nfse/emissao_municipal.py:cancelar": "recebe o transporte de `cancelamento.cancelar`",
    "nfse/emissao_municipal.py:reconsultar_cancelamento": "só o `/v2` chama, com o do ambiente do registro",
    "nfse/lote_municipal.py:enviar": "documentos novos: na v1, sempre reais; no `/v2`, o ambiente do pedido",
    "nfse/consulta_municipal.py:preparar": "consulta por número ou período, não por documento do motor",
}


def test_todo_cliente_da_nfse_pergunta_se_a_nota_e_simulada() -> None:
    sem_decisao = set()
    for arquivo in APP.rglob("*.py"):
        for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
            if not isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            chamadas = {
                getattr(c.func, "attr", getattr(c.func, "id", ""))
                for c in ast.walk(no)
                if isinstance(c, ast.Call)
            }
            if chamadas & MONTADORES and not chamadas & DECISAO:
                sem_decisao.add(f"{arquivo.relative_to(APP).as_posix()}:{no.name}")
    assert sem_decisao == set(SEM_DECISAO_PROPRIA)
