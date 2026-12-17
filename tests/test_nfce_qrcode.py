"""Contrato local do QR Code NFC-e, sem chamada de rede ou credencial real."""

from decimal import Decimal

import pytest
from app.nfe.qrcode import (
    ErroQrCodeNfce,
    hash_online_v2,
    montar_offline_v3,
    montar_online_v2,
    montar_online_v3,
    montar_payload_offline_v3,
)

CHAVE = "28170800156225000131650110000151341562040824"


def test_qrcode_online_v3_nao_exige_csc() -> None:
    assert (
        montar_online_v3(
            chave=CHAVE,
            ambiente="2",
            url_base="https://nfce.exemplo.gov.br/nfce/qrcode",
        )
        == f"https://nfce.exemplo.gov.br/nfce/qrcode?p={CHAVE}|3|2"
    )


def test_qrcode_online_v3_aceita_base_que_ja_tem_p() -> None:
    assert montar_online_v3(
        chave=CHAVE,
        ambiente="1",
        url_base="https://nfce.exemplo.gov.br/nfce/qrcode?p=",
    ).endswith(f"?p={CHAVE}|3|1")


def test_qrcode_v2_reproduz_hash_do_manual_oficial() -> None:
    # Exemplo da seção 4.3.6.1 do Manual DANFE NFC-e/QR Code v6.0.
    csc = "SEU-CODIGO-CSC-CONTRIBUINTE-36-CARACTERES"
    assert (
        hash_online_v2(chave=CHAVE, ambiente="1", id_csc="1", csc=csc)
        == "DC6AE2C2B9A992BE59679AC365E29922DE6B7511"
    )
    assert montar_online_v2(
        chave=CHAVE,
        ambiente="1",
        id_csc="1",
        csc=csc,
        url_base="http://www.sefazexemplo.gov.br/nfce/qrcode",
    ).endswith("|1|DC6AE2C2B9A992BE59679AC365E29922DE6B7511")


def test_payload_offline_v3_preserva_separadores_e_dois_digitos() -> None:
    assert (
        montar_payload_offline_v3(
            chave=CHAVE,
            ambiente="2",
            dia_emissao=2,
            valor_total=Decimal("60.90"),
            tipo_destinatario="2",
            destinatario="12345678901",
        )
        == f"{CHAVE}|3|2|02|60.90|2|12345678901"
    )


def test_qrcode_offline_v3_exige_e_anexa_assinatura_sem_manusear_chave() -> None:
    assert montar_offline_v3(
        chave=CHAVE,
        ambiente="2",
        dia_emissao=2,
        valor_total=Decimal("60.90"),
        tipo_destinatario="2",
        destinatario="12345678901",
        assinatura="assinatura-base64-sem-separador",
        url_base="https://nfce.exemplo.gov.br/nfce/qrcode",
    ).endswith(f"?p={CHAVE}|3|2|02|60.90|2|12345678901|assinatura-base64-sem-separador")


def test_qrcode_offline_v3_recusa_assinatura_ausente_ou_com_separador() -> None:
    comum = {
        "chave": CHAVE,
        "ambiente": "2",
        "dia_emissao": 2,
        "valor_total": Decimal("60.90"),
        "url_base": "https://nfce.exemplo.gov.br/nfce/qrcode",
    }
    for assinatura in ("", "assinatura|injetada", "assinatura com espaço"):
        with pytest.raises(ErroQrCodeNfce):
            montar_offline_v3(**comum, assinatura=assinatura)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"chave": "x" * 44, "ambiente": "2", "url_base": "https://nfce.exemplo/qrcode"},
        {"chave": CHAVE, "ambiente": "9", "url_base": "https://nfce.exemplo/qrcode"},
        {"chave": CHAVE, "ambiente": "2", "url_base": "nfce.exemplo/qrcode"},
    ],
)
def test_qrcode_recusa_entrada_invalida(kwargs: dict[str, str]) -> None:
    with pytest.raises(ErroQrCodeNfce):
        montar_online_v3(**kwargs)


def test_qrcode_recusa_url_com_query_fragment() -> None:
    for url in (
        "https://nfce.exemplo/qrcode?x=1",
        "https://nfce.exemplo/qrcode#fragment",
    ):
        with pytest.raises(ErroQrCodeNfce, match="query ou fragmento"):
            montar_online_v3(chave=CHAVE, ambiente="2", url_base=url)


def test_qrcode_v2_recusa_id_csc_ou_csc_invalido() -> None:
    for id_csc, csc in (("0", "segredo"), ("1", ""), ("1", "segredo\n")):
        with pytest.raises(ErroQrCodeNfce):
            hash_online_v2(chave=CHAVE, ambiente="1", id_csc=id_csc, csc=csc)


@pytest.mark.parametrize(
    "kwargs, mensagem",
    [
        ({"dia_emissao": 0}, "dia"),
        ({"tipo_destinatario": "9"}, "tipo"),
        ({"destinatario": "123"}, "sem tipo"),
        ({"tipo_destinatario": "1", "destinatario": "x"}, "identificação"),
        ({"tipo_destinatario": "3", "destinatario": "123"}, "idEstrangeiro"),
        ({"valor_total": Decimal("-0.01")}, "valor"),
    ],
)
def test_qrcode_offline_recusa_campos_invalidos(kwargs: dict[str, object], mensagem: str) -> None:
    comum: dict[str, object] = {
        "chave": CHAVE,
        "ambiente": "2",
        "dia_emissao": 2,
        "valor_total": Decimal("60.90"),
    }
    comum.update(kwargs)
    with pytest.raises(ErroQrCodeNfce, match=mensagem):
        montar_payload_offline_v3(**comum)


def test_qrcode_offline_recusa_valor_acima_do_limite() -> None:
    with pytest.raises(ErroQrCodeNfce, match="valor"):
        montar_payload_offline_v3(
            chave=CHAVE,
            ambiente="2",
            dia_emissao=2,
            valor_total=Decimal("10000000000000.00"),
        )


def test_qrcode_offline_aceita_dia_31_e_valor_maximo() -> None:
    """Limites do leiaute: dia 31 e teto de valor são válidos, não apenas rejeitados acima."""
    qr = montar_offline_v3(
        chave=CHAVE,
        ambiente="2",
        dia_emissao=31,
        valor_total=Decimal("9999999999999.99"),
        assinatura="assinatura-de-teste",
        url_base="https://nfce.exemplo.gov.br/qrcode",
    )
    assert "|31|9999999999999.99|" in qr


def test_qrcode_online_normaliza_base_com_interrogacao_sobrando() -> None:
    qr = montar_online_v3(chave=CHAVE, ambiente="2", url_base="https://nfce.exemplo.gov.br/qrcode?")
    assert "??" not in qr
    assert qr.endswith("?p=" + CHAVE + "|3|2")


def test_payload_offline_v3_aceita_destinatario_alfanumerico_e_normaliza() -> None:
    """XSD do QR offline: `(([0-9A-Z]{12}[0-9]{2})|([0-9]{11}))?` no destinatário (NT Conjunta 2025.001)."""
    payload = montar_payload_offline_v3(
        chave=CHAVE,
        ambiente="2",
        dia_emissao=2,
        valor_total=Decimal("60.90"),
        tipo_destinatario="2",
        destinatario="12.abc.345/01de-35",
    )
    assert payload == f"{CHAVE}|3|2|02|60.90|2|12ABC34501DE35"


@pytest.mark.parametrize("destinatario", ["123", "1234567890123", "12ABC34501DE3X", "1114447773A"])
def test_payload_offline_v3_recusa_destinatario_fora_do_xsd(destinatario: str) -> None:
    with pytest.raises(ErroQrCodeNfce, match="identificação do destinatário"):
        montar_payload_offline_v3(
            chave=CHAVE,
            ambiente="2",
            dia_emissao=2,
            valor_total=Decimal("60.90"),
            tipo_destinatario="1",
            destinatario=destinatario,
        )
