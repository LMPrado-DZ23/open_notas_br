"""Construção do QR Code da NFC-e conforme o manual nacional vigente.

Esta camada é deliberadamente pura: não consulta a SEFAZ, não guarda CSC e não
faz transmissão. O leiaute 3.00 (Manual DANFE NFC-e/QR Code v6.0) é o padrão
preferido para NFC-e emitida online; para CNPJ ele dispensa CSC/idCSC. A UF
fornece apenas a URL pública de consulta, que deve vir do catálogo fiscal.

O leiaute 2.00, que usa CSC, permanece suportado por uma função separada para
compatibilidade com UFs/instalações que ainda o exigirem. Segredo nunca aparece
em retorno, log ou exceção.
"""

from __future__ import annotations

import hashlib
import re
from decimal import Decimal
from urllib.parse import urlsplit

from notasbr.cadastros import forma_cnpj_ou_cpf, normalizar_documento
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave


class ErroQrCodeNfce(ValueError):
    """Parâmetros insuficientes ou inválidos para o QR Code da NFC-e."""


_ID_CSC = re.compile(r"^[1-9][0-9]{0,5}$")


def _validar_chave(chave: str) -> str:
    # `TNFe/infNFeSupl/qrCode` (nfe_v4.00.xsd): `p=([0-9]{6}[0-9A-Z]{12}[0-9]{16}...)`, letra só no CNPJ.
    if not forma_chave(chave):
        raise ErroQrCodeNfce(f"chave de acesso da NFC-e: {MENSAGEM_CHAVE_INVALIDA}")
    return chave


def _validar_ambiente(ambiente: str) -> str:
    if ambiente not in {"1", "2"}:
        raise ErroQrCodeNfce("tpAmb deve ser 1 (produção) ou 2 (homologação)")
    return ambiente


def _base_qrcode(url: str) -> str:
    """Normaliza a base pública sem aceitar esquema ausente ou URL ambígua."""
    partes = urlsplit(url)
    if partes.scheme not in {"http", "https"} or not partes.netloc:
        raise ErroQrCodeNfce("URL do QR Code deve ser uma URL HTTP(S) absoluta")
    if partes.fragment or (partes.query and partes.query != "p="):
        raise ErroQrCodeNfce("URL base do QR Code não deve conter query ou fragmento")
    if partes.query == "p=":
        return url[: url.index("?")] + "?p="
    return url.rstrip("?")


def _montar_url(base: str, parametros: str) -> str:
    separador = "" if base.endswith("?p=") else "?p="
    return f"{base}{separador}{parametros}"


def montar_online_v3(*, chave: str, ambiente: str, url_base: str) -> str:
    """Monta o QR Code online v3: ``<chave>|3|<tpAmb>``.

    A versão 3 é a especificação vigente do manual v6.0 e não usa CSC. A
    assinatura da NFC-e continua sendo exigida pelo XML; este QR é apenas o
    apontador público para consulta da nota autorizada.
    """
    chave = _validar_chave(chave)
    ambiente = _validar_ambiente(ambiente)
    return _montar_url(_base_qrcode(url_base), f"{chave}|3|{ambiente}")


def hash_online_v2(*, chave: str, ambiente: str, id_csc: str, csc: str) -> str:
    """Calcula o hash SHA-1 do QR v2 online, sem expor o CSC.

    O formato oficial é ``chave|2|tpAmb|idCSC + CSC``. Esta função existe para
    UFs que ainda exigem o leiaute legado; novas integrações devem preferir v3.
    """
    chave = _validar_chave(chave)
    ambiente = _validar_ambiente(ambiente)
    if not _ID_CSC.fullmatch(id_csc):
        raise ErroQrCodeNfce("idCSC deve ser um número de 1 a 6 dígitos sem zeros à esquerda")
    if not csc or "\n" in csc or "\r" in csc:
        raise ErroQrCodeNfce("CSC ausente ou inválido")
    material = f"{chave}|2|{ambiente}|{id_csc}{csc}".encode()
    # O Manual DANFE NFC-e/QR Code v6.0 fixa SHA-1 para o leiaute legado v2.
    # Este hash autentica o payload fiscal com o CSC; não é usado como primitiva
    # geral de segurança, por isso o sinalizador explícito satisfaz o SAST.
    return hashlib.sha1(material, usedforsecurity=False).hexdigest().upper()


def montar_online_v2(*, chave: str, ambiente: str, id_csc: str, csc: str, url_base: str) -> str:
    """Monta o QR Code online v2 para compatibilidade com a UF."""
    chave = _validar_chave(chave)
    ambiente = _validar_ambiente(ambiente)
    hash_qr = hash_online_v2(chave=chave, ambiente=ambiente, id_csc=id_csc, csc=csc)
    return _montar_url(_base_qrcode(url_base), f"{chave}|2|{ambiente}|{id_csc}|{hash_qr}")


def montar_payload_offline_v3(
    *,
    chave: str,
    ambiente: str,
    dia_emissao: int,
    valor_total: Decimal,
    tipo_destinatario: str = "",
    destinatario: str = "",
) -> str:
    """Monta o material que deve ser assinado no QR v3 offline.

    A assinatura RSA-SHA1 é aplicada pelo mesmo certificado que assina a
    NFC-e. A função não assina por conta própria para manter a chave privada no
    cofre e em memória apenas durante a operação autorizada.
    """
    chave = _validar_chave(chave)
    ambiente = _validar_ambiente(ambiente)
    if not 1 <= dia_emissao <= 31:
        raise ErroQrCodeNfce("dia da emissão deve estar entre 1 e 31")
    if tipo_destinatario not in {"", "1", "2", "3"}:
        raise ErroQrCodeNfce("tipo do destinatário deve ser vazio, 1, 2 ou 3")
    if tipo_destinatario == "" and destinatario:
        raise ErroQrCodeNfce("destinatário não pode ser informado sem tipo")
    # `TNFe/infNFeSupl/qrCode` offline (nfe_v4.00.xsd): `(([0-9A-Z]{12}[0-9]{2})|([0-9]{11}))?`, CNPJ alfanumérico
    # (NT 2025.001) ou CPF; máscara e minúscula viram a forma canônica.
    if tipo_destinatario in {"1", "2"}:
        destinatario = normalizar_documento(destinatario)
        if not forma_cnpj_ou_cpf(destinatario):
            raise ErroQrCodeNfce(
                "identificação do destinatário deve ser CNPJ (14 posições, alfanumérico aceito) ou CPF (11 dígitos)"
            )
    if tipo_destinatario == "3" and destinatario:
        raise ErroQrCodeNfce("idEstrangeiro não é aceito sem regra específica da UF")
    if valor_total < 0 or valor_total > Decimal("9999999999999.99"):
        raise ErroQrCodeNfce("valor total fora do limite do QR Code")
    valor = f"{valor_total.quantize(Decimal('0.01')):.2f}"
    return "|".join(
        [chave, "3", ambiente, f"{dia_emissao:02d}", valor, tipo_destinatario, destinatario]
    )


def montar_offline_v3(
    *,
    chave: str,
    ambiente: str,
    dia_emissao: int,
    valor_total: Decimal,
    assinatura: str,
    url_base: str,
    tipo_destinatario: str = "",
    destinatario: str = "",
) -> str:
    """Monta a URL completa do QR Code v3 para NFC-e offline.

    A assinatura é recebida já calculada pela camada de cofre/assinatura. Esta
    função não acessa certificado, não assina e não transmite; isso mantém a
    chave privada fora do módulo de composição do QR Code.
    """
    if not assinatura or "|" in assinatura or any(c.isspace() for c in assinatura):
        raise ErroQrCodeNfce("assinatura do QR Code offline ausente ou inválida")
    payload = montar_payload_offline_v3(
        chave=chave,
        ambiente=ambiente,
        dia_emissao=dia_emissao,
        valor_total=valor_total,
        tipo_destinatario=tipo_destinatario,
        destinatario=destinatario,
    )
    return _montar_url(_base_qrcode(url_base), f"{payload}|{assinatura}")


__all__ = [
    "ErroQrCodeNfce",
    "hash_online_v2",
    "montar_offline_v3",
    "montar_online_v2",
    "montar_online_v3",
    "montar_payload_offline_v3",
]
