"""Eventos da prestação do CT-e (610110/610111, 110160, 110170, 110180/110181, 110190/110191).

Cada evento é montado, assinado e validado nos dois XSD oficiais (`eventoCTe_v4.00.xsd` e o do detalhe), e cada
regra local recusa com o código do MOC CT-e 4.00 ou da NT 2023.002 v1.01.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from app.certificates.cofre import CertificadoA1
from app.cte import evento
from app.cte import eventos_prestacao as ev
from app.cte.evento import ErroEventoCTe
from lxml import etree

from tests.cte_comum import CNPJ, CNPJ_DESTINATARIO, CPF, NS, chave_cte, chave_nfe
from tests.cteos_comum import chave_os

FUSO = timezone(timedelta(hours=-3))
EMISSAO = datetime(2026, 11, 26, 12, 0, tzinfo=FUSO)
PROTOCOLO = "152260000000001"
PROTOCOLO_EVENTO = "152260000000002"
CHAVE = chave_cte()


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _entrega(**extra) -> ev.Entrega:
    base = {
        "protocolo_cte": PROTOCOLO,
        "data_hora": EMISSAO + timedelta(days=1),
        "documento_recebedor": "123456789",
        "nome_recebedor": "RECEBEDOR TESTE",
        "imagem": b"imagem-do-comprovante",
        "data_hora_hash": EMISSAO + timedelta(days=1, minutes=5),
        "chaves_nfe": (chave_nfe(1), chave_nfe(2)),
        "posicao": ev.Posicao(Decimal("-16.686891"), Decimal("-49.264794")),
    }
    base.update(extra)
    return ev.Entrega(**base)


def _insucesso(**extra) -> ev.Insucesso:
    base = {
        "protocolo_cte": PROTOCOLO,
        "data_hora_tentativa": EMISSAO + timedelta(days=1),
        "motivo": "4",
        "justificativa": "PORTARIA FECHADA NO HORARIO",
        "tentativa": 2,
        "imagem": b"foto",
        "data_hora_hash": EMISSAO + timedelta(days=1),
        "chaves_nfe": (chave_nfe(1),),
        "posicao": ev.Posicao(Decimal("16.000001"), Decimal("49.5")),
    }
    base.update(extra)
    return ev.Insucesso(**base)


def _gtv(**extra) -> ev.GTV:
    base = {
        "numero": "1001",
        "identificador": "AIDF1",
        "data_emissao": date(2026, 11, 26),
        "digito": "7",
        "quantidade": Decimal("3"),
        "especies": (ev.Especie("1", Decimal("1000.00")), ev.Especie("2")),
        "remetente": ev.ParteGTV(nome="BANCO REMETENTE", uf="GO", cnpj=CNPJ, ie="123456789"),
        "destinatario": ev.ParteGTV(nome="LOJA DESTINO", uf="DF", cpf=CPF),
        "serie": "1",
        "subserie": "1",
        "placa": "ABC1D23",
        "uf_veiculo": "GO",
        "rntrc": "ISENTO",
    }
    base.update(extra)
    return ev.GTV(**base)


EVENTOS = {
    "610110": lambda: ev.montar_desacordo(
        chave=CHAVE,
        cnpj_tomador=CNPJ_DESTINATARIO,
        observacao="MERCADORIA NAO FOI ENTREGUE",
        ambiente="2",
    ),
    "610111": lambda: ev.montar_cancelamento_desacordo(
        chave=CHAVE,
        cnpj_tomador=CNPJ_DESTINATARIO,
        protocolo_desacordo=PROTOCOLO_EVENTO,
        ambiente="2",
    ),
    "110160": lambda: ev.montar_registro_multimodal(
        chave=CHAVE,
        cnpj=CNPJ,
        registro="TRANSBORDO NO PORTO DE SANTOS",
        documento="123",
        ambiente="2",
    ),
    "110170": lambda: ev.montar_gtv(chave=chave_os(), cnpj=CNPJ, guias=(_gtv(),), ambiente="2"),
    "110180": lambda: ev.montar_comprovante_entrega(
        chave=CHAVE, cnpj=CNPJ, entrega=_entrega(), emissao_cte=EMISSAO, ambiente="2"
    ),
    "110181": lambda: ev.montar_cancelamento_comprovante(
        chave=CHAVE,
        cnpj=CNPJ,
        protocolo_cte=PROTOCOLO,
        protocolo_comprovante=PROTOCOLO_EVENTO,
        ambiente="2",
    ),
    "110190": lambda: ev.montar_insucesso_entrega(
        chave=CHAVE, cnpj=CNPJ, insucesso=_insucesso(), emissao_cte=EMISSAO, ambiente="2"
    ),
    "110191": lambda: ev.montar_cancelamento_insucesso(
        chave=CHAVE,
        cnpj=CNPJ,
        protocolo_cte=PROTOCOLO,
        protocolo_insucesso=PROTOCOLO_EVENTO,
        ambiente="2",
    ),
}


@pytest.mark.parametrize("tipo", sorted(EVENTOS))
def test_evento_assinado_valida_nos_dois_xsd(certificado, tipo: str) -> None:
    assinado = evento.assinar(EVENTOS[tipo](), certificado)
    raiz = etree.fromstring(assinado)
    assert raiz.findtext(f"{{{NS}}}infEvento/{{{NS}}}tpEvento") == tipo


def test_hash_do_comprovante_e_o_da_imagem() -> None:
    raiz = etree.fromstring(EVENTOS["110180"]())
    esperado = base64.b64encode(
        hashlib.sha1(CHAVE.encode() + base64.b64encode(b"imagem-do-comprovante")).digest()
    ).decode()
    assert raiz.findtext(f".//{{{NS}}}hashEntrega") == esperado
    assert raiz.findtext(f".//{{{NS}}}latitude") == "-16.686891"


def test_insucesso_sem_opcionais(certificado) -> None:
    sem = _insucesso(
        motivo="1",
        justificativa=None,
        tentativa=None,
        imagem=None,
        data_hora_hash=None,
        chaves_nfe=(),
        posicao=None,
    )
    xml = ev.montar_insucesso_entrega(
        chave=CHAVE, cnpj=CNPJ, insucesso=sem, emissao_cte=EMISSAO, ambiente="2"
    )
    raiz = etree.fromstring(evento.assinar(xml, certificado))
    assert raiz.find(f".//{{{NS}}}hashTentativaEntrega") is None


def test_multimodal_sem_documento(certificado) -> None:
    xml = ev.montar_registro_multimodal(
        chave=CHAVE, cnpj=CNPJ, registro="TRANSBORDO NO PORTO DE SANTOS", ambiente="2"
    )
    assert b"<nDoc>" not in evento.assinar(xml, certificado)


def test_gtv_sem_opcionais(certificado) -> None:
    guia = _gtv(serie=None, subserie=None, placa=None, uf_veiculo=None, rntrc=None)
    xml = ev.montar_gtv(chave=chave_os(), cnpj=CNPJ, guias=(guia,), ambiente="2")
    assert b"<placa>" not in evento.assinar(xml, certificado)


class TestRecusas:
    def test_sequencia_maxima(self) -> None:
        with pytest.raises(ErroEventoCTe, match="rejeição 636"):
            ev.montar_desacordo(
                chave=CHAVE, cnpj_tomador=CNPJ, observacao="X" * 20, ambiente="2", n_seq=21
            )

    def test_observacao_e_registro_curtos(self) -> None:
        with pytest.raises(ErroEventoCTe, match="15 a 255"):
            ev.montar_desacordo(chave=CHAVE, cnpj_tomador=CNPJ, observacao="CURTA", ambiente="2")
        with pytest.raises(ErroEventoCTe, match="15 a 1000"):
            ev.montar_registro_multimodal(chave=CHAVE, cnpj=CNPJ, registro="CURTO", ambiente="2")

    def test_protocolo(self) -> None:
        with pytest.raises(ErroEventoCTe, match="15 dígitos"):
            ev.montar_cancelamento_desacordo(
                chave=CHAVE, cnpj_tomador=CNPJ, protocolo_desacordo="123", ambiente="2"
            )

    def test_datas_da_entrega(self) -> None:
        def comprovante(entrega: ev.Entrega, emissao: datetime = EMISSAO) -> bytes:
            return ev.montar_comprovante_entrega(
                chave=CHAVE, cnpj=CNPJ, entrega=entrega, emissao_cte=emissao, ambiente="2"
            )

        with pytest.raises(ErroEventoCTe, match="rejeição 872"):
            comprovante(_entrega(data_hora=EMISSAO - timedelta(hours=1)))
        with pytest.raises(ErroEventoCTe, match="rejeição 873"):
            comprovante(_entrega(data_hora_hash=EMISSAO - timedelta(hours=1)))
        with pytest.raises(ErroEventoCTe, match="fuso"):
            comprovante(_entrega(), emissao=EMISSAO.replace(tzinfo=None))
        with pytest.raises(ErroEventoCTe, match="imagem"):
            comprovante(_entrega(imagem=b""))
        with pytest.raises(ErroEventoCTe, match="rejeição 860"):
            comprovante(_entrega(chaves_nfe=(CHAVE,)))
        # MOC 4.00 §6.8.1 O15: duplicidade no comprovante é 861 (924 é a do insucesso, NT 2023.002 O15).
        with pytest.raises(ErroEventoCTe, match="rejeição 861"):
            comprovante(_entrega(chaves_nfe=(chave_nfe(1),) * 2))
        with pytest.raises(ErroEventoCTe, match="2000"):
            comprovante(_entrega(chaves_nfe=tuple(chave_nfe(n) for n in range(1, 2002))))
        with pytest.raises(ErroEventoCTe, match="6 casas"):
            comprovante(_entrega(posicao=ev.Posicao(Decimal("1.1234567"), Decimal("1"))))

    def test_regras_do_insucesso(self) -> None:
        def insucesso(**extra) -> bytes:
            return ev.montar_insucesso_entrega(
                chave=CHAVE,
                cnpj=CNPJ,
                insucesso=_insucesso(**extra),
                emissao_cte=EMISSAO,
                ambiente="2",
            )

        with pytest.raises(ErroEventoCTe, match="rejeição 918"):
            insucesso(data_hora_tentativa=EMISSAO - timedelta(hours=1))
        with pytest.raises(ErroEventoCTe, match="rejeição 926"):
            insucesso(justificativa=None)
        with pytest.raises(ErroEventoCTe, match="rejeição 926"):
            insucesso(motivo="2")
        with pytest.raises(ErroEventoCTe, match="vão juntas"):
            insucesso(imagem=None)
        with pytest.raises(ErroEventoCTe, match="rejeição 919"):
            insucesso(data_hora_hash=EMISSAO - timedelta(hours=1))
        with pytest.raises(ErroEventoCTe, match="rejeição 923"):
            insucesso(chaves_nfe=("1" * 44,))

    def test_regras_da_gtv(self) -> None:
        def gtv(*guias: ev.GTV, chave: str | None = None) -> bytes:
            return ev.montar_gtv(chave=chave or chave_os(), cnpj=CNPJ, guias=guias, ambiente="2")

        with pytest.raises(ErroEventoCTe, match="modelo 67"):
            gtv(_gtv(), chave=CHAVE)
        with pytest.raises(ErroEventoCTe, match="ao menos uma GTV"):
            gtv()
        with pytest.raises(ErroEventoCTe, match="repetida"):
            gtv(_gtv(), _gtv())
        with pytest.raises(ErroEventoCTe, match="espécie"):
            gtv(_gtv(especies=()))
        remetente = _gtv().remetente
        with pytest.raises(ErroEventoCTe, match="exatamente um documento"):
            gtv(_gtv(remetente=replace(remetente, cpf=CPF)))
        with pytest.raises(ErroEventoCTe, match="rejeição 415"):
            gtv(_gtv(remetente=replace(remetente, cnpj="11222333000182")))
        with pytest.raises(ErroEventoCTe, match="rejeição 237"):
            gtv(_gtv(destinatario=replace(_gtv().destinatario, cpf="11144477736")))


def test_tipos_novos_tem_xsd_registrado() -> None:
    for nome in ("evPrestDesacordo", "evCECTe", "evIECTe", "evGTV", "evRegMultimodal"):
        assert evento.SCHEMA_DO_DETALHE[nome].is_file()


class TestSequenciaEDatasAteAgora:
    """MOC §6.8.1/§6.9.1 e NT 2023.002 (1-999) e as datas "superior a data/hora atual" (872, 873, 918, 919)."""

    def test_comprovante_e_insucesso_vao_ate_999(self) -> None:
        for n_seq in (21, 999):
            ev.montar_comprovante_entrega(
                chave=CHAVE,
                cnpj=CNPJ,
                entrega=_entrega(),
                emissao_cte=EMISSAO,
                ambiente="2",
                n_seq=n_seq,
            )
            ev.montar_insucesso_entrega(
                chave=CHAVE,
                cnpj=CNPJ,
                insucesso=_insucesso(),
                emissao_cte=EMISSAO,
                ambiente="2",
                n_seq=n_seq,
            )
            ev.montar_cancelamento_comprovante(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo_cte=PROTOCOLO,
                protocolo_comprovante=PROTOCOLO_EVENTO,
                ambiente="2",
                n_seq=n_seq,
            )
            ev.montar_cancelamento_insucesso(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo_cte=PROTOCOLO,
                protocolo_insucesso=PROTOCOLO_EVENTO,
                ambiente="2",
                n_seq=n_seq,
            )
        with pytest.raises(ErroEventoCTe, match="rejeição 636"):
            ev.montar_comprovante_entrega(
                chave=CHAVE,
                cnpj=CNPJ,
                entrega=_entrega(),
                emissao_cte=EMISSAO,
                ambiente="2",
                n_seq=1000,
            )
        with pytest.raises(ErroEventoCTe, match="rejeição 636"):
            ev.montar_insucesso_entrega(
                chave=CHAVE,
                cnpj=CNPJ,
                insucesso=_insucesso(),
                emissao_cte=EMISSAO,
                ambiente="2",
                n_seq=1000,
            )

    def test_datas_depois_de_agora_sao_recusadas(self) -> None:
        agora = EMISSAO + timedelta(days=1, minutes=1)
        for campo, regra in (("data_hora", "872"), ("data_hora_hash", "873")):
            with pytest.raises(ErroEventoCTe, match=f"rejeição {regra}"):
                ev.montar_comprovante_entrega(
                    chave=CHAVE,
                    cnpj=CNPJ,
                    entrega=_entrega(**{campo: agora + timedelta(seconds=1)}),
                    emissao_cte=EMISSAO,
                    ambiente="2",
                    agora=agora,
                )
        for campo, regra in (("data_hora_tentativa", "918"), ("data_hora_hash", "919")):
            with pytest.raises(ErroEventoCTe, match=f"rejeição {regra}"):
                ev.montar_insucesso_entrega(
                    chave=CHAVE,
                    cnpj=CNPJ,
                    insucesso=_insucesso(**{campo: agora + timedelta(seconds=1)}),
                    emissao_cte=EMISSAO,
                    ambiente="2",
                    agora=agora,
                )
        # No limite exato vale.
        ev.montar_comprovante_entrega(
            chave=CHAVE,
            cnpj=CNPJ,
            entrega=_entrega(data_hora=agora, data_hora_hash=agora),
            emissao_cte=EMISSAO,
            ambiente="2",
            agora=agora,
        )


def test_duplicidade_de_nfe_no_insucesso_e_924() -> None:
    with pytest.raises(ErroEventoCTe, match="rejeição 924"):
        ev.montar_insucesso_entrega(
            chave=CHAVE,
            cnpj=CNPJ,
            insucesso=_insucesso(chaves_nfe=(chave_nfe(1),) * 2),
            emissao_cte=EMISSAO,
            ambiente="2",
        )
