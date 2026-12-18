"""Eventos da prestação do CT-e 4.00 além do cancelamento e da CC-e: montagem do `eventoCTe` e regras locais.

| Evento | Código | Quem | Fonte | XSD do detalhe |
|---|---|---|---|---|
| Prestação do serviço em desacordo | 610110 | tomador (57 e 67) | MOC 4.00 §3.7.1 e §6.5 | `evPrestDesacordo_v4.00.xsd` |
| Cancelamento do desacordo | 610111 | tomador (57 e 67) | MOC 4.00 §6.6 | `evCancPrestDesacordo_v4.00.xsd` |
| Registro do multimodal | 110160 | emitente (57) | MOC 4.00 §6.3 | `evRegMultimodal_v4.00.xsd` |
| Informações da GTV | 110170 | emitente (67) | MOC 4.00 §6.7 | `evGTV_v4.00.xsd` |
| Comprovante de entrega | 110180 | emitente (57) | MOC 4.00 §6.8 | `evCECTe_v4.00.xsd` |
| Cancelamento do comprovante | 110181 | emitente (57) | MOC 4.00 §6.9 | `evCancCECTe_v4.00.xsd` |
| Insucesso na entrega | 110190 | emitente (57) | NT CT-e 2023.002 v1.01 §2 | `evIECTe_v4.00.xsd` |
| Cancelamento do insucesso | 110191 | emitente (57) | NT CT-e 2023.002 v1.01 §3 | `evCancIECTe_v4.00.xsd` |

O cabeçalho (`infEvento`, Id, `cOrgao`, sequência) e a validação nos dois XSD (o genérico e o do detalhe) são os de
`app.cte.evento`. As regras conferidas aqui são as que não dependem da base do autorizador: sequência máxima (636),
datas da entrega e do hash contra a emissão do CT-e (872/873, 918/919), chaves de NF-e (860/923) e repetidas (861 no comprovante, MOC §6.8.1 O15; 924 no insucesso, NT 2023.002 O15),
justificativa do motivo "outros" (926), CNPJ/CPF do remetente e do destinatário da GTV (415, 416, 208, 237) e GTV
repetida no evento. O `hashEntrega`/`hashTentativaEntrega` é o SHA-1 em Base64 da chave do CT-e concatenada com o
Base64 da imagem (documentação do campo no XSD): é calculado da imagem recebida, nunca informado solto.

O registro desses eventos (rota, idempotência, prova e roteamento por autorizador) não está neste módulo: na SVC só o
cancelamento é aceito (NT 2026.004 v1.02 §6, regra N09), e o registro existente (`app.cte.evento_registro`) já trata
o roteamento do cancelamento.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from lxml import etree

from app.core.fiscal import dh_emi
from app.cte.comum import decimal_formatado, dinheiro_opcional
from app.cte.evento import NS_CTE, ErroEventoCTe, _cabecalho_evento
from notasbr.cadastros import cnpj_valido, cpf_valido
from notasbr.chave import chave_valida

TIPO_DESACORDO = "610110"
TIPO_CANCELAMENTO_DESACORDO = "610111"
TIPO_REGISTRO_MULTIMODAL = "110160"
TIPO_GTV = "110170"
TIPO_COMPROVANTE_ENTREGA = "110180"
TIPO_CANCELAMENTO_COMPROVANTE = "110181"
TIPO_INSUCESSO_ENTREGA = "110190"
TIPO_CANCELAMENTO_INSUCESSO = "110191"

#: Maior `nSeqEvento` por tipo (regra O01, rejeição 636): MOC 4.00 §6.3.1 (1-20), §6.5.1 e §6.6.1 (1-20), §6.7.1
#: (1-99), §6.8.1 e §6.9.1 (1-999); NT CT-e 2023.002 v1.01, regra O01 dos dois eventos de insucesso (1-999).
SEQUENCIA_MAXIMA = {
    TIPO_DESACORDO: 20,
    TIPO_CANCELAMENTO_DESACORDO: 20,
    TIPO_REGISTRO_MULTIMODAL: 20,
    TIPO_GTV: 99,
    TIPO_COMPROVANTE_ENTREGA: 999,
    TIPO_CANCELAMENTO_COMPROVANTE: 999,
    TIPO_INSUCESSO_ENTREGA: 999,
    TIPO_CANCELAMENTO_INSUCESSO: 999,
}
#: Motivo "outros" do insucesso: exige `xJustMotivo` (NT 2023.002, regra Q18, rejeição 926).
MOTIVO_OUTROS = "4"
LIMITE_NFE = 2000


def _sub(pai: etree._Element, tag: str, texto: object | None = None) -> etree._Element:
    el = etree.SubElement(pai, f"{{{NS_CTE}}}{tag}")
    if texto is not None:
        el.text = str(texto)
    return el


def _protocolo(valor: str, rotulo: str) -> str:
    if len(valor) != 15 or not (valor.isascii() and valor.isdigit()):
        raise ErroEventoCTe(f"{rotulo} precisa ter 15 dígitos: {valor!r}")
    return valor


def _cabecalho(
    tipo: str, *, chave: str, cnpj: str, n_seq: int, ambiente: str, dh_evento: str | None
) -> tuple[etree._Element, etree._Element]:
    if n_seq > SEQUENCIA_MAXIMA[tipo]:
        raise ErroEventoCTe(
            f"rejeição 636: sequência do evento {tipo} vai até {SEQUENCIA_MAXIMA[tipo]} (recebido {n_seq})"
        )
    return _cabecalho_evento(
        chave=chave, tipo=tipo, cnpj=cnpj, n_seq=n_seq, ambiente=ambiente, dh_evento=dh_evento
    )


def _xml(raiz: etree._Element) -> bytes:
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def _fuso(valor: datetime, rotulo: str) -> datetime:
    if valor.tzinfo is None:
        raise ErroEventoCTe(f"{rotulo} precisa de fuso horário (TDateTimeUTC)")
    return valor


def _chaves_nfe(chaves: tuple[str, ...], *, invalida: str, duplicada: str) -> None:
    if len(chaves) > LIMITE_NFE:
        raise ErroEventoCTe("infEntrega: no máximo 2000 NF-e")
    vistas: set[str] = set()
    for chave in chaves:
        if not chave_valida(chave) or chave[20:22] != "55":
            raise ErroEventoCTe(f"rejeição {invalida}: chave de acesso da NF-e inválida [{chave}]")
        if chave in vistas:
            raise ErroEventoCTe(f"rejeição {duplicada}: NF-e em duplicidade no evento [{chave}]")
        vistas.add(chave)


def hash_imagem(chave: str, imagem: bytes) -> str:
    """SHA-1 em Base64 da chave do CT-e concatenada com o Base64 da imagem (documentação de `hashEntrega`).

    O SHA-1 é imposto pelo leiaute (não protege nada: `usedforsecurity=False`).
    """
    conteudo = chave.encode("ascii") + base64.b64encode(imagem)
    return base64.b64encode(hashlib.sha1(conteudo, usedforsecurity=False).digest()).decode("ascii")


@dataclass(frozen=True, slots=True)
class Posicao:
    """Latitude e longitude do ponto de entrega: as duas ou nenhuma."""

    latitude: Decimal
    longitude: Decimal


def _coordenada(valor: Decimal, campo: str) -> str:
    """`TLatitude`/`TLongitude`: 6 casas, sinal só no negativo, sem arredondar."""
    try:
        texto = decimal_formatado(abs(valor), 6, campo=campo)
    except ValueError as exc:
        raise ErroEventoCTe(str(exc)) from exc
    return f"-{texto}" if valor < 0 else texto


def _posicao(pai: etree._Element, posicao: Posicao | None) -> None:
    if posicao is not None:
        _sub(pai, "latitude", _coordenada(posicao.latitude, "latitude"))
        _sub(pai, "longitude", _coordenada(posicao.longitude, "longitude"))


# ---------------------------------------------------------------------------
# Desacordo (tomador)
# ---------------------------------------------------------------------------


def montar_desacordo(
    *,
    chave: str,
    cnpj_tomador: str,
    observacao: str,
    ambiente: str,
    n_seq: int = 1,
    dh_evento: str | None = None,
) -> bytes:
    """610110: o tomador declara a prestação em desacordo; `observacao` com 15 a 255 caracteres (XSD)."""
    texto = " ".join(observacao.split())
    if not 15 <= len(texto) <= 255:
        raise ErroEventoCTe(
            f"observação do desacordo precisa ter de 15 a 255 caracteres: {len(texto)}"
        )
    raiz, det = _cabecalho(
        TIPO_DESACORDO,
        chave=chave,
        cnpj=cnpj_tomador,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = _sub(det, "evPrestDesacordo")
    _sub(dados, "descEvento", "Prestação do Serviço em Desacordo")
    _sub(dados, "indDesacordoOper", "1")
    _sub(dados, "xObs", texto)
    return _xml(raiz)


def montar_cancelamento_desacordo(
    *,
    chave: str,
    cnpj_tomador: str,
    protocolo_desacordo: str,
    ambiente: str,
    n_seq: int = 1,
    dh_evento: str | None = None,
) -> bytes:
    """610111: cancela o desacordo pelo protocolo do evento 610110."""
    raiz, det = _cabecalho(
        TIPO_CANCELAMENTO_DESACORDO,
        chave=chave,
        cnpj=cnpj_tomador,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = _sub(det, "evCancPrestDesacordo")
    _sub(dados, "descEvento", "Cancelamento Prestação do Serviço em Desacordo")
    _sub(dados, "nProtEvPrestDes", _protocolo(protocolo_desacordo, "protocolo do desacordo"))
    return _xml(raiz)


# ---------------------------------------------------------------------------
# Multimodal e GTV (emitente)
# ---------------------------------------------------------------------------


def montar_registro_multimodal(
    *,
    chave: str,
    cnpj: str,
    registro: str,
    ambiente: str,
    documento: str | None = None,
    n_seq: int = 1,
    dh_evento: str | None = None,
) -> bytes:
    """110160: registro do multimodal (o autorizador exige CT-e multimodal, regra 679)."""
    texto = " ".join(registro.split())
    if not 15 <= len(texto) <= 1000:
        raise ErroEventoCTe(f"xRegistro precisa ter de 15 a 1000 caracteres: {len(texto)}")
    raiz, det = _cabecalho(
        TIPO_REGISTRO_MULTIMODAL,
        chave=chave,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = _sub(det, "evRegMultimodal")
    _sub(dados, "descEvento", "Registro Multimodal")
    _sub(dados, "xRegistro", texto)
    if documento is not None:
        _sub(dados, "nDoc", documento)
    return _xml(raiz)


@dataclass(frozen=True, slots=True)
class ParteGTV:
    nome: str
    uf: str
    cnpj: str | None = None
    cpf: str | None = None
    ie: str | None = None


@dataclass(frozen=True, slots=True)
class Especie:
    #: 1 numerário, 2 cheque, 3 moeda, 4 outros (documentação do XSD).
    tipo: str
    valor: Decimal | None = None


@dataclass(frozen=True, slots=True)
class GTV:
    numero: str
    identificador: str
    data_emissao: date
    digito: str
    quantidade: Decimal
    especies: tuple[Especie, ...]
    remetente: ParteGTV
    destinatario: ParteGTV
    serie: str | None = None
    subserie: str | None = None
    placa: str | None = None
    uf_veiculo: str | None = None
    rntrc: str | None = None


def _parte_gtv(pai: etree._Element, tag: str, parte: ParteGTV, regras: tuple[str, str]) -> None:
    if (parte.cnpj is None) == (parte.cpf is None):
        raise ErroEventoCTe(f"{tag} da GTV exige exatamente um documento: CNPJ ou CPF")
    if parte.cnpj is not None and not cnpj_valido(parte.cnpj):
        raise ErroEventoCTe(f"rejeição {regras[0]}: CNPJ do {tag} da GTV inválido")
    if parte.cpf is not None and not cpf_valido(parte.cpf):
        raise ErroEventoCTe(f"rejeição {regras[1]}: CPF do {tag} da GTV inválido")
    el = _sub(pai, tag)
    _sub(el, "CNPJ" if parte.cnpj else "CPF", parte.cnpj or parte.cpf)
    if parte.ie is not None:
        _sub(el, "IE", parte.ie)
    _sub(el, "UF", parte.uf)
    _sub(el, "xNome", parte.nome)


def montar_gtv(
    *,
    chave: str,
    cnpj: str,
    guias: tuple[GTV, ...],
    ambiente: str,
    n_seq: int = 1,
    dh_evento: str | None = None,
) -> bytes:
    """110170 (CT-e OS de valores): informações das GTV transportadas."""
    if chave[20:22] != "67":
        raise ErroEventoCTe("evento de GTV (110170) é do CT-e OS (modelo 67)")
    if not guias:
        raise ErroEventoCTe("evento de GTV exige ao menos uma GTV")
    vistas: set[tuple[str, str]] = set()
    raiz, det = _cabecalho(
        TIPO_GTV, chave=chave, cnpj=cnpj, n_seq=n_seq, ambiente=ambiente, dh_evento=dh_evento
    )
    dados = _sub(det, "evGTV")
    _sub(dados, "descEvento", "Informações da GTV")
    for guia in guias:
        if (guia.numero, guia.identificador) in vistas:
            raise ErroEventoCTe(
                f"GTV repetida no evento (nDoc {guia.numero}, id {guia.identificador})"
            )
        vistas.add((guia.numero, guia.identificador))
        if not guia.especies:
            raise ErroEventoCTe("GTV exige ao menos uma espécie transportada")
        inf = _sub(dados, "infGTV")
        _sub(inf, "nDoc", guia.numero)
        _sub(inf, "id", guia.identificador)
        if guia.serie is not None:
            _sub(inf, "serie", guia.serie)
        if guia.subserie is not None:
            _sub(inf, "subserie", guia.subserie)
        _sub(inf, "dEmi", guia.data_emissao.isoformat())
        _sub(inf, "nDV", guia.digito)
        _sub(inf, "qCarga", decimal_formatado(guia.quantidade, 4, campo="infGTV/qCarga"))
        for especie in guia.especies:
            esp = _sub(inf, "infEspecie")
            _sub(esp, "tpEspecie", especie.tipo)
            valor = dinheiro_opcional(especie.valor, "infEspecie/vEspecie")
            if valor is not None:
                _sub(esp, "vEspecie", valor)
        _parte_gtv(inf, "rem", guia.remetente, ("415", "416"))
        _parte_gtv(inf, "dest", guia.destinatario, ("208", "237"))
        for tag, valor in (("placa", guia.placa), ("UF", guia.uf_veiculo), ("RNTRC", guia.rntrc)):
            if valor is not None:
                _sub(inf, tag, valor)
    return _xml(raiz)


# ---------------------------------------------------------------------------
# Comprovante e insucesso de entrega (emitente)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Entrega:
    """Quem recebeu, quando, a imagem do comprovante e as NF-e entregues."""

    protocolo_cte: str
    data_hora: datetime
    documento_recebedor: str
    nome_recebedor: str
    imagem: bytes
    data_hora_hash: datetime
    chaves_nfe: tuple[str, ...] = ()
    posicao: Posicao | None = None


def montar_comprovante_entrega(
    *,
    chave: str,
    cnpj: str,
    entrega: Entrega,
    emissao_cte: datetime,
    ambiente: str,
    n_seq: int = 1,
    dh_evento: str | None = None,
    agora: datetime | None = None,
) -> bytes:
    """110180: comprovante de entrega; datas da entrega e do hash entre a emissão e agora (872/873, O06/O07)."""
    limite = agora or datetime.now(UTC)
    if _fuso(entrega.data_hora, "dhEntrega") < _fuso(emissao_cte, "emissão do CT-e"):
        raise ErroEventoCTe("rejeição 872: data e hora da entrega anterior à emissão do CT-e")
    if entrega.data_hora > limite:
        raise ErroEventoCTe("rejeição 872: data e hora da entrega posterior à data atual")
    if _fuso(entrega.data_hora_hash, "dhHashEntrega") < emissao_cte:
        raise ErroEventoCTe(
            "rejeição 873: data e hora do hash do comprovante anterior à emissão do CT-e"
        )
    if entrega.data_hora_hash > limite:
        raise ErroEventoCTe(
            "rejeição 873: data e hora do hash do comprovante posterior à data atual"
        )
    if not entrega.imagem:
        raise ErroEventoCTe("comprovante de entrega exige a imagem (o hash é calculado dela)")
    _chaves_nfe(entrega.chaves_nfe, invalida="860", duplicada="861")
    raiz, det = _cabecalho(
        TIPO_COMPROVANTE_ENTREGA,
        chave=chave,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = _sub(det, "evCECTe")
    _sub(dados, "descEvento", "Comprovante de Entrega do CT-e")
    _sub(dados, "nProt", _protocolo(entrega.protocolo_cte, "protocolo do CT-e"))
    _sub(dados, "dhEntrega", dh_emi(entrega.data_hora))
    _sub(dados, "nDoc", entrega.documento_recebedor)
    _sub(dados, "xNome", entrega.nome_recebedor)
    _posicao(dados, entrega.posicao)
    _sub(dados, "hashEntrega", hash_imagem(chave, entrega.imagem))
    _sub(dados, "dhHashEntrega", dh_emi(entrega.data_hora_hash))
    for chave_nfe in entrega.chaves_nfe:
        _sub(_sub(dados, "infEntrega"), "chNFe", chave_nfe)
    return _xml(raiz)


def montar_cancelamento_comprovante(
    *,
    chave: str,
    cnpj: str,
    protocolo_cte: str,
    protocolo_comprovante: str,
    ambiente: str,
    n_seq: int = 1,
    dh_evento: str | None = None,
) -> bytes:
    """110181: cancela o comprovante de entrega pelo protocolo do evento 110180."""
    raiz, det = _cabecalho(
        TIPO_CANCELAMENTO_COMPROVANTE,
        chave=chave,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = _sub(det, "evCancCECTe")
    _sub(dados, "descEvento", "Cancelamento do Comprovante de Entrega do CT-e")
    _sub(dados, "nProt", _protocolo(protocolo_cte, "protocolo do CT-e"))
    _sub(dados, "nProtCE", _protocolo(protocolo_comprovante, "protocolo do comprovante"))
    return _xml(raiz)


@dataclass(frozen=True, slots=True)
class Insucesso:
    protocolo_cte: str
    data_hora_tentativa: datetime
    #: 1 recebedor não encontrado, 2 recusa do recebedor, 3 endereço inexistente, 4 outros (com justificativa).
    motivo: str
    justificativa: str | None = None
    tentativa: int | None = None
    imagem: bytes | None = None
    data_hora_hash: datetime | None = None
    chaves_nfe: tuple[str, ...] = ()
    posicao: Posicao | None = None


def montar_insucesso_entrega(
    *,
    chave: str,
    cnpj: str,
    insucesso: Insucesso,
    emissao_cte: datetime,
    ambiente: str,
    n_seq: int = 1,
    dh_evento: str | None = None,
    agora: datetime | None = None,
) -> bytes:
    """110190 (NT CT-e 2023.002 v1.01): tentativa de entrega sem sucesso; datas entre a emissão e agora."""
    limite = agora or datetime.now(UTC)
    if _fuso(insucesso.data_hora_tentativa, "dhTentativaEntrega") < _fuso(
        emissao_cte, "emissão do CT-e"
    ):
        raise ErroEventoCTe(
            "rejeição 918: data e hora da tentativa de entrega anterior à emissão do CT-e"
        )
    if insucesso.data_hora_tentativa > limite:
        raise ErroEventoCTe(
            "rejeição 918: data e hora da tentativa de entrega posterior à data atual"
        )
    if (insucesso.motivo == MOTIVO_OUTROS) != (insucesso.justificativa is not None):
        raise ErroEventoCTe(
            "rejeição 926: justificativa do insucesso (xJustMotivo) é obrigatória com o motivo 4 (outros) e só com ele"
        )
    if (insucesso.imagem is None) != (insucesso.data_hora_hash is None):
        raise ErroEventoCTe("imagem e data do hash da tentativa vão juntas (hashTentativaEntrega)")
    if (
        insucesso.data_hora_hash is not None
        and _fuso(insucesso.data_hora_hash, "dhHashTentativaEntrega") < emissao_cte
    ):
        raise ErroEventoCTe(
            "rejeição 919: data e hora do hash do insucesso anterior à emissão do CT-e"
        )
    if insucesso.data_hora_hash is not None and insucesso.data_hora_hash > limite:
        raise ErroEventoCTe("rejeição 919: data e hora do hash do insucesso posterior à data atual")
    _chaves_nfe(insucesso.chaves_nfe, invalida="923", duplicada="924")
    raiz, det = _cabecalho(
        TIPO_INSUCESSO_ENTREGA,
        chave=chave,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = _sub(det, "evIECTe")
    _sub(dados, "descEvento", "Insucesso na Entrega do CT-e")
    _sub(dados, "nProt", _protocolo(insucesso.protocolo_cte, "protocolo do CT-e"))
    _sub(dados, "dhTentativaEntrega", dh_emi(insucesso.data_hora_tentativa))
    if insucesso.tentativa is not None:
        _sub(dados, "nTentativa", f"{insucesso.tentativa:03d}")
    _sub(dados, "tpMotivo", insucesso.motivo)
    if insucesso.justificativa is not None:
        _sub(dados, "xJustMotivo", " ".join(insucesso.justificativa.split()))
    _posicao(dados, insucesso.posicao)
    if insucesso.imagem is not None and insucesso.data_hora_hash is not None:
        _sub(dados, "hashTentativaEntrega", hash_imagem(chave, insucesso.imagem))
        _sub(dados, "dhHashTentativaEntrega", dh_emi(insucesso.data_hora_hash))
    for chave_nfe in insucesso.chaves_nfe:
        _sub(_sub(dados, "infEntrega"), "chNFe", chave_nfe)
    return _xml(raiz)


def montar_cancelamento_insucesso(
    *,
    chave: str,
    cnpj: str,
    protocolo_cte: str,
    protocolo_insucesso: str,
    ambiente: str,
    n_seq: int = 1,
    dh_evento: str | None = None,
) -> bytes:
    """110191: cancela o insucesso pelo protocolo do evento 110190."""
    raiz, det = _cabecalho(
        TIPO_CANCELAMENTO_INSUCESSO,
        chave=chave,
        cnpj=cnpj,
        n_seq=n_seq,
        ambiente=ambiente,
        dh_evento=dh_evento,
    )
    dados = _sub(det, "evCancIECTe")
    _sub(dados, "descEvento", "Cancelamento do Insucesso de Entrega do CT-e")
    _sub(dados, "nProt", _protocolo(protocolo_cte, "protocolo do CT-e"))
    _sub(dados, "nProtIE", _protocolo(protocolo_insucesso, "protocolo do insucesso"))
    return _xml(raiz)


__all__ = [
    "GTV",
    "SEQUENCIA_MAXIMA",
    "Entrega",
    "Especie",
    "Insucesso",
    "ParteGTV",
    "Posicao",
    "hash_imagem",
    "montar_cancelamento_comprovante",
    "montar_cancelamento_desacordo",
    "montar_cancelamento_insucesso",
    "montar_comprovante_entrega",
    "montar_desacordo",
    "montar_gtv",
    "montar_insucesso_entrega",
    "montar_registro_multimodal",
]
