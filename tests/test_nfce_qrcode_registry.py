"""Registry UF → versão e URL do QR Code da NFC-e (`app.nfe.qrcode_uf`) e os exemplos oficiais do QR.

Exemplos copiados do "Manual de Padrões Técnicos do DANFE NFC-e e QR Code" v6.0
(`sources/oficiais/insumos-2026-12-03/nfe/manuais/Especif-DANFE-NFC-e-e-Qr-Code-Verso-6.0.pdf`):

- §4.3.6.1, p. 25 e 26: QR v2 on-line, hash `DC6AE2C2B9A992BE59679AC365E29922DE6B7511`;
- §4.4.1, p. 30 (Tabela 6): QR v3 on-line, `...?p=<chave_acesso>|<3>|<tpAmb>`;
- §4.4.2, p. 31 (Tabela 7): QR v3 off-line, `...|<dia>|<vNF>|<tp_idDest>|<idDest>|<assinatura>`, a assinatura
  RSA-SHA1 em Base64 dos parâmetros 1 a 7 com o certificado que assina a NFC-e.
"""

from __future__ import annotations

import base64
import re
from datetime import date
from decimal import Decimal

import pytest
from app.core.ufs import siglas
from app.nfe import qrcode_uf
from app.nfe.qrcode import hash_online_v2, montar_offline_v3, montar_online_v2, montar_online_v3

#: §4.3.6.1 (p. 25): chave e CSC do exemplo hipotético; o CSC concatenado é o do Passo 2.
CHAVE_V2 = "28170800156225000131650110000151341562040824"
CSC_EXEMPLO = "SEU-CODIGO-CSC-CONTRIBUINTE-36-CARACTERES"
#: §4.3.6.2 (p. 27): chave do exemplo off-line (dia 02, vNF 60.90).
CHAVE_OFFLINE = "28170800156225000131650110000151349562040824"
EXEMPLO_BASE = "http://www.sefazexemplo.gov.br/nfce/qrcode?p="
#: §4.4.2 (p. 31): assinatura do exemplo hipotético (Base64 de 128 bytes, RSA de 1024 bits).
ASSINATURA_EXEMPLO = (
    "ZZSKiypy7fkg22MUv6TUh71EI+wLYWr/fUHJy3PyWnL7d5mzEqtxu6bVbhE7AeNiDTirh1u9gVfC2Hw+Lsno2XNL5FRUc5NcuMTT2hA6E9HY"
    "C9gryvtWAIgiCZUNG5cWWLCh0G62QdnNe8iSrlSooQu9Z5g1vbGaTFMxaugzzvo="
)
DEPOIS = date(2026, 12, 15)
SP_QR = "https://www.nfce.fazenda.sp.gov.br/qrcode"
SP_CONSULTA = "https://www.nfce.fazenda.sp.gov.br/NFCeConsultaPublica"


GO_NOVA = "https://nfeweb.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe"
GO_ANTIGA = "http://nfe.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe"
GO_CONSULTA = "www.sefaz.go.gov.br/nfce/consulta"


def _conferir(**trocas):
    dados = {
        "uf": "GO",
        "tp_amb": "1",
        "versao": "3",
        "url_qrcode": GO_NOVA,
        "url_consulta": "https://www.sefaz.go.gov.br/nfce/consulta",
        "tp_emis": "1",
        "pessoa_fisica": False,
        "hoje": DEPOIS,
    }
    dados.update(trocas)
    return qrcode_uf.resolver(**dados)


def test_registry_tem_as_27_ufs_com_v3_e_v2_e_fonte_em_cada_linha() -> None:
    assert set(qrcode_uf.registry()) == set(siglas())
    for regra in qrcode_uf.registry().values():
        assert [v.versao for v in regra.versoes] == ["3", "2"]
        assert all(v.fonte.startswith("NT 2025.001 v1.03") for v in regra.versoes)
        assert set(regra.urls_consulta) == {"1", "2"}
    # v2 sem data de fim: a NT diz "Futuramente (sem data definida)" (§02.1).
    assert qrcode_uf.V2.ate is None


def test_so_am_e_ma_ficam_sem_url_utilizavel_e_dizem_por_que() -> None:
    sem_url = {
        (uf, ambiente)
        for uf, regra in qrcode_uf.registry().items()
        for ambiente in ("1", "2")
        if ambiente not in regra.urls_qrcode
    }
    assert sem_url == {("AM", "1"), ("AM", "2"), ("MA", "1"), ("MA", "2")}
    assert "sem esquema" in qrcode_uf.regra("AM").motivos["1"]
    assert "espaço" in qrcode_uf.regra("MA").motivos["2"]
    assert qrcode_uf.regra("sp").fonte_url == qrcode_uf.FONTE_URL_SP
    assert qrcode_uf.regra("GO").fonte_url == qrcode_uf.FONTE_URL_NACIONAL


def test_uf_sem_linha_utilizavel_usa_a_url_do_pedido_e_sem_ela_recusa() -> None:
    urls = _conferir(uf="AM", url_qrcode="https://qualquer.exemplo/qr", url_consulta=None)
    assert urls.url_qrcode == "https://qualquer.exemplo/qr"
    assert urls.url_consulta == "www.sefaz.am.gov.br/nfce/consulta"
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="sem URL do QR Code utilizável para AM"):
        _conferir(uf="AM", url_qrcode=None)


def test_sem_url_no_pedido_o_motor_preenche_pela_fonte_vigente() -> None:
    urls = _conferir(url_qrcode=None, url_consulta=None)
    assert (urls.url_qrcode, urls.url_consulta) == (GO_NOVA, GO_CONSULTA)


def test_urlchave_confere_sem_o_esquema_e_sai_como_veio() -> None:
    assert _conferir(url_consulta=GO_CONSULTA).url_consulta == GO_CONSULTA
    assert _conferir().url_consulta == "https://www.sefaz.go.gov.br/nfce/consulta"
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="consulta pela chave de GO"):
        _conferir(url_consulta="www.sefaz.go.gov.br/outra/consulta")


@pytest.mark.parametrize(
    ("dia", "aceitas"),
    [
        (date(2025, 6, 15), {GO_ANTIGA}),
        # Produção de GO (v2, que não depende da implantação do v3): na sobreposição que a página publica (a
        # partir de 16/06, até 30/08), as duas valem.
        (date(2025, 6, 16), {GO_ANTIGA, GO_NOVA}),
        (date(2025, 8, 30), {GO_ANTIGA, GO_NOVA}),
        (date(2025, 8, 31), {GO_NOVA}),
    ],
)
def test_vigencia_da_pagina_decide_a_url_aceita(dia, aceitas) -> None:
    for url in (GO_ANTIGA, GO_NOVA):
        if url in aceitas:
            assert _conferir(versao="2", url_qrcode=url, hoje=dia).url_qrcode == url
        else:
            with pytest.raises(qrcode_uf.QrCodeRecusado, match="fora da fonte oficial"):
                _conferir(versao="2", url_qrcode=url, hoje=dia)


def test_vigencia_em_producao_de_go() -> None:
    # v3 exige 01/09/2025 em produção: a antiga de produção (até 30/08) já não vale com o v3.
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="fora da fonte oficial"):
        _conferir(url_qrcode=GO_ANTIGA, hoje=date(2025, 9, 1))
    assert _conferir(url_qrcode=None, hoje=date(2025, 9, 1)).url_qrcode == GO_NOVA


def test_sem_url_vigente_na_data_recusa(monkeypatch) -> None:
    vencida = qrcode_uf.RegraQrUf(
        uf="GO",
        versoes=(qrcode_uf.V3, qrcode_uf.V2),
        urls_qrcode={"1": (qrcode_uf.UrlVigente(GO_ANTIGA, ate=date(2025, 1, 1)),)},
        urls_consulta={"1": (GO_CONSULTA,)},
    )
    monkeypatch.setitem(qrcode_uf.registry(), "GO", vencida)
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="nenhuma URL do QR Code de GO"):
        _conferir(url_qrcode=None)


@pytest.mark.parametrize(
    ("url_qrcode", "url_consulta", "tp_amb"),
    [
        (SP_QR + "?p=", SP_CONSULTA, "1"),
        (
            "https://www.nfce.fazenda.sp.gov.br/NFCeConsultaPublica/Paginas/ConsultaQRCode.aspx",
            SP_CONSULTA + "/",
            "1",
        ),
        (
            "https://www.homologacao.nfce.fazenda.sp.gov.br/qrcode",
            "https://www.homologacao.nfce.fazenda.sp.gov.br/consulta",
            "2",
        ),
    ],
)
def test_sp_aceita_as_urls_da_pagina_oficial(url_qrcode, url_consulta, tp_amb) -> None:
    _conferir(uf="SP", url_qrcode=url_qrcode, url_consulta=url_consulta, tp_amb=tp_amb)


@pytest.mark.parametrize(
    ("trocas", "trecho"),
    [
        ({"url_qrcode": "https://outra.sp.gov.br/qrcode"}, "URL de QR Code de SP"),
        ({"url_consulta": "https://outra.sp.gov.br/consulta"}, "URL de consulta pela chave de SP"),
        # A URL de produção não vale em homologação.
        ({"tp_amb": "2"}, "URL de QR Code de SP (tpAmb 2)"),
    ],
)
def test_sp_recusa_url_fora_da_fonte(trocas, trecho) -> None:
    dados = {"uf": "SP", "url_qrcode": SP_QR, "url_consulta": SP_CONSULTA, **trocas}
    with pytest.raises(qrcode_uf.QrCodeRecusado, match=re.escape(trecho)) as erro:
        _conferir(**dados)
    assert "URLWebServices.html" in str(erro.value)


@pytest.mark.parametrize(
    ("tp_amb", "primeiro_dia"), [("1", date(2025, 9, 1)), ("2", date(2025, 6, 2))]
)
def test_v3_vale_a_partir_da_implantacao_da_nt(tp_amb, primeiro_dia) -> None:
    _conferir(tp_amb=tp_amb, url_qrcode=None, url_consulta=None, hoje=primeiro_dia)
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="fora da vigência"):
        _conferir(
            tp_amb=tp_amb,
            url_qrcode=None,
            url_consulta=None,
            hoje=date.fromordinal(primeiro_dia.toordinal() - 1),
        )


def test_versao_com_data_de_fim_e_recusada_depois_dela(monkeypatch) -> None:
    """A vigência manda: se a fonte trouxer data de fim, o dia seguinte é recusado."""
    encerrada = qrcode_uf.VersaoQr(
        versao="2",
        desde={"1": date.min},
        ate=date(2026, 1, 1),
        fonte="fonte",
        aceita_pessoa_fisica=False,
    )
    atual = qrcode_uf.regra("GO")
    monkeypatch.setitem(
        qrcode_uf.registry(),
        "GO",
        qrcode_uf.RegraQrUf(
            uf="GO",
            versoes=(qrcode_uf.V3, encerrada),
            urls_qrcode=atual.urls_qrcode,
            urls_consulta=atual.urls_consulta,
        ),
    )
    _conferir(versao="2", hoje=date(2026, 1, 1))
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="fora da vigência"):
        _conferir(versao="2", hoje=date(2026, 1, 2))


def test_v2_so_na_emissao_normal() -> None:
    _conferir(versao="2")
    for tp_emis in ("9", "4"):
        with pytest.raises(qrcode_uf.QrCodeRecusado, match="só é montado na emissão normal"):
            _conferir(versao="2", tp_emis=tp_emis)
    _conferir(tp_emis="9")


def test_v2_recusado_para_pessoa_fisica_e_v3_aceito() -> None:
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="444"):
        _conferir(versao="2", pessoa_fisica=True)
    _conferir(pessoa_fisica=True)


def test_versao_ou_uf_desconhecida_e_recusada() -> None:
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="não existe no registry"):
        _conferir(versao="1")
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="UF 'XX' desconhecida"):
        _conferir(uf="XX")


# ------------------------------------------------------------------ exemplos dos documentos oficiais


def test_v2_online_reproduz_o_exemplo_do_manual() -> None:
    """§4.3.6.1, p. 26: a 2ª parte da URL é `chave|2|1|1|hash`."""
    assert (
        hash_online_v2(chave=CHAVE_V2, ambiente="1", id_csc="1", csc=CSC_EXEMPLO)
        == "DC6AE2C2B9A992BE59679AC365E29922DE6B7511"
    )
    assert (
        montar_online_v2(
            chave=CHAVE_V2, ambiente="1", id_csc="1", csc=CSC_EXEMPLO, url_base=EXEMPLO_BASE
        )
        == EXEMPLO_BASE + CHAVE_V2 + "|2|1|1|DC6AE2C2B9A992BE59679AC365E29922DE6B7511"
    )


def test_v3_online_segue_o_modelo_da_tabela_6() -> None:
    """§4.4.1, p. 30: `http://www.sefazexemplo.gov.br/nfce/qrcode?p=<chave_acesso>|<3>|<tpAmb>`."""
    assert (
        montar_online_v3(chave=CHAVE_V2, ambiente="1", url_base=EXEMPLO_BASE)
        == f"{EXEMPLO_BASE}{CHAVE_V2}|3|1"
    )


def test_v3_offline_segue_o_modelo_da_tabela_7() -> None:
    """§4.4.2, p. 31: oito parâmetros; sem destinatário, só os separadores; a assinatura é Base64.

    A assinatura do exemplo não pode ser conferida (o manual não publica o certificado): confere-se a forma, e a
    assinatura do motor é verificada com a chave pública em `test_contingencia_nfce`.
    """
    url = montar_offline_v3(
        chave=CHAVE_OFFLINE,
        ambiente="1",
        dia_emissao=2,
        valor_total=Decimal("60.90"),
        assinatura=ASSINATURA_EXEMPLO,
        url_base=EXEMPLO_BASE,
    )
    assert url == f"{EXEMPLO_BASE}{CHAVE_OFFLINE}|3|1|02|60.90|||{ASSINATURA_EXEMPLO}"
    assert len(base64.b64decode(ASSINATURA_EXEMPLO, validate=True)) == 128


@pytest.mark.parametrize(
    "url",
    ["javascript://www.sefaz.go.gov.br/nfce/consulta", "file://www.sefaz.go.gov.br/nfce/consulta"],
)
def test_urlchave_com_esquema_estranho_e_recusada_mesmo_com_o_endereco_oficial(url) -> None:
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="só sem esquema, http ou https"):
        _conferir(url_consulta=url)
    for aceita in (GO_CONSULTA, "http://" + GO_CONSULTA, "HTTPS://" + GO_CONSULTA):
        assert _conferir(url_consulta=aceita).url_consulta == aceita


@pytest.mark.parametrize(
    "url", ["javascript://alert(1)", "ftp://sefaz.am.gov.br/qr", "https://", "sefaz.am.gov.br/qr"]
)
def test_uf_sem_linha_utilizavel_exige_http_ou_https_com_host(url) -> None:
    with pytest.raises(qrcode_uf.QrCodeRecusado, match="http ou https com host"):
        _conferir(uf="AM", url_qrcode=url, url_consulta=None)
