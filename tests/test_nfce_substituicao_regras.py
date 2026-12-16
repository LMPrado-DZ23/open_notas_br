"""Regras da NT 2018.004 §2.7 conferidas antes de enviar o cancelamento por substituição (110112).

Cada teste muda **um** dado do par válido e espera a recusa com a regra da NT; o par válido passa. As fronteiras de
prazo (168 h da autorização) e de emissão (2 h) são testadas nos dois lados.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.core.catalogo_erros import CodigoErro
from app.db.models.invoice import FiscalDocument
from app.nfe import cancelamento_substituicao as subst
from app.nfe.base import digito_verificador
from app.nfe.evento import (
    TP_CANCELAMENTO_SUBSTITUICAO,
    cancelamento_substituicao,
    montar_evento,
)
from app.nfe.validacao import ErroValidacaoNFe
from lxml import etree

NS = "http://www.portalfiscal.inf.br/nfe"
AUTORIZADA_EM = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
EMITIDA_EM = datetime(2026, 12, 10, 11, 59, tzinfo=UTC)
CNPJ = "11222333000181"


def _chave(*, uf="52", cnpj=CNPJ, modelo="65", numero=1, tp_emis="1") -> str:
    chave = f"{uf}2612{cnpj}{modelo}001{numero:09d}{tp_emis}12345678"
    return chave + "0"


ITEM = {
    "cProd": "1",
    "cEAN": "SEM GTIN",
    "xProd": "Produto",
    "NCM": "22030000",
    "CFOP": "5102",
    "uCom": "UN",
    "qCom": "1.0000",
    "vUnCom": "10.0000000000",
    "vProd": "10.00",
    "indTot": "1",
}


def _nfe(
    chave: str,
    *,
    dh_emi: str,
    v_nf="10.00",
    v_icms="0.00",
    dest: dict[str, str] | None = None,
    itens: list[dict[str, str]] | None = None,
) -> str:
    destinatario = dest if dest is not None else {"CPF": "11144477735"}
    dets = "".join(
        f'<det nItem="{i}"><prod>'
        + "".join(f"<{k}>{v}</{k}>" for k, v in item.items())
        + "</prod></det>"
        for i, item in enumerate(itens if itens is not None else [ITEM], start=1)
    )
    bloco_dest = (
        "<dest>" + "".join(f"<{k}>{v}</{k}>" for k, v in destinatario.items()) + "</dest>"
        if destinatario
        else ""
    )
    return (
        f'<NFe xmlns="{NS}"><infNFe Id="NFe{chave}" versao="4.00"><ide><dhEmi>{dh_emi}</dhEmi></ide>'
        f"{bloco_dest}{dets}<total><ICMSTot><vICMS>{v_icms}</vICMS><vNF>{v_nf}</vNF></ICMSTot></total>"
        "</infNFe></NFe>"
    )


def _proc(chave: str, *, cstat="100", dh_recbto: str | None = AUTORIZADA_EM.isoformat()) -> str:
    recebido = f"<dhRecbto>{dh_recbto}</dhRecbto>" if dh_recbto else ""
    return (
        f'<nfeProc xmlns="{NS}" versao="4.00"><protNFe versao="4.00"><infProt><tpAmb>2</tpAmb>'
        f"<chNFe>{chave}</chNFe>{recebido}<nProt>152260000000001</nProt><cStat>{cstat}</cStat>"
        "<xMotivo>Autorizado</xMotivo></infProt></protNFe></nfeProc>"
    )


def _doc(
    chave: str, *, protocolo="152260000000001", codigo="100", proc=None, **xml
) -> FiscalDocument:
    xml.setdefault("dh_emi", EMITIDA_EM.isoformat())
    return FiscalDocument(
        chave=chave,
        protocolo=protocolo,
        codigo_status=codigo,
        xml_assinado=_nfe(chave, **xml),
        xml_autorizado=proc if proc is not None else _proc(chave),
    )


CANCELADA = _chave(numero=1, tp_emis="1")
SUBSTITUTA = _chave(numero=2, tp_emis="9")
AGORA = AUTORIZADA_EM + timedelta(hours=1)


def _par(
    cancelada: FiscalDocument | None = None, substituta: FiscalDocument | None = None
) -> subst.Par:
    return subst.Par(
        cancelada=cancelada or _doc(CANCELADA),
        substituta=substituta
        or _doc(SUBSTITUTA, dh_emi=(EMITIDA_EM + timedelta(minutes=10)).isoformat()),
    )


def _recusa(par: subst.Par, *, agora: datetime = AGORA) -> str:
    with pytest.raises(subst.SubstituicaoRecusada) as exc:
        subst.conferir(par, agora=agora)
    return exc.value.regra


def test_par_valido_passa() -> None:
    subst.conferir(_par(), agora=AGORA)


@pytest.mark.parametrize(
    ("cancelada", "regra"),
    [
        (_doc(CANCELADA, codigo="CANCELADA"), "2P12-22 (580)"),
        (_doc(CANCELADA, protocolo=None), "2P12-22 (580)"),
        (_doc(CANCELADA, proc=_proc(CANCELADA, cstat="110")), "2P12-22 (580)"),
        (_doc(_chave(numero=1, tp_emis="9")), "P15-10 (920)"),
        (_doc(CANCELADA, proc=_proc(CANCELADA, dh_recbto=None)), "2P12-18 (501)"),
    ],
)
def test_nota_a_cancelar_fora_da_regra(cancelada: FiscalDocument, regra: str) -> None:
    assert _recusa(_par(cancelada=cancelada)) == f"NT 2018.004 {regra}"


def test_prazo_de_168_horas_da_autorizacao_nos_dois_lados() -> None:
    # 168 horas da autorização: NT 2018.004 §2 e regra 2P12-18 (escrito aqui, não lido da constante).
    subst.conferir(_par(), agora=AUTORIZADA_EM + timedelta(hours=168))
    regra = _recusa(_par(), agora=AUTORIZADA_EM + timedelta(hours=168, seconds=1))
    assert regra == "NT 2018.004 2P12-18 (501)"


def test_fora_do_prazo_vira_409_e_nao_autorizada_tambem() -> None:
    prazo = subst.SubstituicaoRecusada("NT 2018.004 2P12-18 (501)", "vencido")
    estado = subst.SubstituicaoRecusada("NT 2018.004 2P12-22 (580)", "cancelada")
    leiaute = subst.SubstituicaoRecusada("NT 2018.004 5P31-24 (915)", "valor")
    assert subst.erro_de_cliente(prazo).codigo is CodigoErro.EVENTO_FORA_DO_PRAZO
    assert subst.erro_de_cliente(estado).codigo is CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO
    erro = subst.erro_de_cliente(leiaute)
    assert erro.codigo is CodigoErro.REGRA_LEIAUTE
    assert erro.extras["detalhes"] == [{"regra": "NT 2018.004 5P31-24 (915)", "recebido": "valor"}]


@pytest.mark.parametrize(
    ("chave", "regra"),
    [
        (CANCELADA, "P31-38 (911)"),
        (_chave(uf="35", numero=2, tp_emis="9"), "P31-42 a P31-52 (911)"),
        (_chave(cnpj="99888777000166", numero=2, tp_emis="9"), "P31-42 a P31-52 (911)"),
        (_chave(modelo="55", numero=2, tp_emis="9"), "P31-42 a P31-52 (911)"),
        (_chave(numero=2, tp_emis="1"), "P15-10 (920)"),
    ],
)
def test_chave_substituta_fora_da_regra(chave: str, regra: str) -> None:
    substituta = _doc(chave)
    assert _recusa(_par(substituta=substituta)) == f"NT 2018.004 {regra}"


@pytest.mark.parametrize(
    ("substituta", "regra"),
    [
        (_doc(SUBSTITUTA, codigo="CANCELADA"), "5P31-14 (913)"),
        (_doc(SUBSTITUTA, protocolo=None, proc=""), "5P31-10 (912)"),
        (_doc(SUBSTITUTA, proc=_proc(SUBSTITUTA, cstat="204")), "5P31-10 (912)"),
    ],
)
def test_substituta_sem_autorizacao_ou_cancelada(substituta: FiscalDocument, regra: str) -> None:
    assert _recusa(_par(substituta=substituta)) == f"NT 2018.004 {regra}"


def test_autorizada_fora_de_prazo_150_vale_como_autorizacao() -> None:
    substituta = _doc(SUBSTITUTA, proc=_proc(SUBSTITUTA, cstat="150"))
    subst.conferir(_par(substituta=substituta), agora=AGORA)


def test_emissao_da_substituta_ate_2_horas_nos_dois_lados() -> None:
    # 2 horas: NT 2018.004 regra 5P31-20 (escrito aqui, não lido da constante).
    no_limite = _doc(SUBSTITUTA, dh_emi=(EMITIDA_EM + timedelta(hours=2)).isoformat())
    subst.conferir(_par(substituta=no_limite), agora=AGORA)
    passou = _doc(SUBSTITUTA, dh_emi=(EMITIDA_EM + timedelta(hours=2, seconds=1)).isoformat())
    assert _recusa(_par(substituta=passou)) == "NT 2018.004 5P31-20 (914)"
    sem_data = _doc(SUBSTITUTA, dh_emi="sem-data")
    assert _recusa(_par(substituta=sem_data)) == "NT 2018.004 5P31-20 (914)"


@pytest.mark.parametrize(
    ("xml", "regra"),
    [
        ({"v_nf": "10.01"}, "5P31-24 (915)"),
        ({"v_nf": "x"}, "5P31-24 (915)"),
        ({"v_icms": "1.00"}, "5P31-28 (916)"),
        ({"dest": {"CPF": "52998224725"}}, "5P31-32 (917)"),
        ({"dest": {"CPF": "11144477735", "IE": "123"}}, "5P31-32 (917)"),
        ({"itens": [ITEM, ITEM]}, "5P31-36 (918)"),
    ],
)
def test_dados_da_substituta_diferentes(xml: dict, regra: str) -> None:
    xml.setdefault("dh_emi", EMITIDA_EM.isoformat())
    assert _recusa(_par(substituta=_doc(SUBSTITUTA, **xml))) == f"NT 2018.004 {regra}"


def test_valores_iguais_com_escrita_diferente_passam() -> None:
    subst.conferir(_par(substituta=_doc(SUBSTITUTA, v_nf="10.0")), agora=AGORA)


def test_cancelada_sem_destinatario_nao_compara_o_destinatario() -> None:
    par = _par(
        cancelada=_doc(CANCELADA, dest={}), substituta=_doc(SUBSTITUTA, dest={"CPF": "52998224725"})
    )
    subst.conferir(par, agora=AGORA)


#: NT 2018.004 regra 5P31-40: "Verificar divergência para os campos cProd, cEAN, xProd, NCM, CFOP, uCom, qCom,
#: vUnCom, vProd, indTot" — copiado da NT, não da constante.
CAMPOS_DA_NT = (
    "cProd",
    "cEAN",
    "xProd",
    "NCM",
    "CFOP",
    "uCom",
    "qCom",
    "vUnCom",
    "vProd",
    "indTot",
)


def test_lista_de_campos_e_a_da_nt() -> None:
    assert subst.CAMPOS_ITEM == CAMPOS_DA_NT


@pytest.mark.parametrize("campo", CAMPOS_DA_NT)
def test_cada_campo_do_item_e_comparado(campo: str) -> None:
    diferente = {**ITEM, campo: ITEM[campo] + "9"}
    regra = _recusa(_par(substituta=_doc(SUBSTITUTA, itens=[diferente])))
    assert regra == "NT 2018.004 5P31-40 (919)"


def test_evento_110112_segue_o_leiaute_e_recusa_chave_substituta_invalida() -> None:
    evento = cancelamento_substituicao(
        chave=CANCELADA,
        cnpj=CNPJ,
        protocolo="152260000000001",
        justificativa="NFC-e emitida em duplicidade",
        chave_substituta=SUBSTITUTA,
        tp_amb="2",
    )
    det = etree.fromstring(montar_evento(evento)).find(f".//{{{NS}}}detEvento")
    assert det is not None
    assert [etree.QName(filho).localname for filho in det] == [
        "descEvento",
        "cOrgaoAutor",
        "tpAutor",
        "verAplic",
        "nProt",
        "xJust",
        "chNFeRef",
    ]
    assert det.findtext(f"{{{NS}}}descEvento") == "Cancelamento por substituicao"
    assert det.findtext(f"{{{NS}}}cOrgaoAutor") == "52"
    assert det.findtext(f"{{{NS}}}tpAutor") == "1"
    assert evento.tp_evento == TP_CANCELAMENTO_SUBSTITUICAO
    with pytest.raises(ErroValidacaoNFe, match="substituta"):
        cancelamento_substituicao(
            chave=CANCELADA,
            cnpj=CNPJ,
            protocolo="152260000000001",
            justificativa="NFC-e emitida em duplicidade",
            chave_substituta="123",
            tp_amb="2",
        )


def test_substituta_emitida_antes_da_cancelada_passa() -> None:
    """A 5P31-20 só limita por cima ("maior que 2 horas da data de emissão da NF-e a ser cancelada")."""
    antes = _doc(SUBSTITUTA, dh_emi=(EMITIDA_EM - timedelta(hours=3)).isoformat())
    subst.conferir(_par(substituta=antes), agora=AGORA)


def test_cancelada_com_cpf_e_substituta_sem_destinatario_e_917() -> None:
    sem_dest = _doc(SUBSTITUTA, dest={})
    assert _recusa(_par(substituta=sem_dest)) == "NT 2018.004 5P31-32 (917)"


async def test_digito_verificador_da_substituta_antes_de_ir_ao_banco() -> None:
    """`sessao=None`: se a conferência fosse ao banco, o teste quebraria com AttributeError."""
    valida = CANCELADA[:43] + digito_verificador(CANCELADA[:43])
    errada = valida[:43] + str((int(valida[43]) + 1) % 10)
    with pytest.raises(subst.SubstituicaoRecusada) as exc:
        await subst.localizar(None, tenant_id=None, chave=valida, chave_substituta=errada)  # type: ignore[arg-type]
    assert exc.value.regra == "NT 2018.004 P31-14 (910)"
