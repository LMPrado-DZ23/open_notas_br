"""Manifestação do destinatário: os quatro eventos, assinatura e leitura do retorno.

O teste que mais importa aqui é o **mapeamento código → texto**: o próprio XSD oficial documenta
`210200 = Confirmacao da Operacao` e `210210 = Ciencia da Operacao`, o contrário do que boa parte das referências
de terceiro diz. Trocar os dois faz o autorizador registrar outra manifestação — e ninguém percebe, porque as duas
"funcionam".

Também se prova: `xJust` só existe nos dois eventos que exigem; a assinatura é **por evento**, não do envelope; e
o `cStat` do lote (`128`) não é o do evento (`135`/`573`).
"""

from __future__ import annotations

from datetime import datetime

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.schemas import raiz_schemas
from app.nfe.manifestacao import (
    DESCRICOES,
    ORGAO_AMBIENTE_NACIONAL,
    TIPO_CIENCIA,
    TIPO_CONFIRMACAO,
    TIPO_DESCONHECIMENTO,
    TIPO_NAO_REALIZADA,
    ErroManifestacao,
    assinar_env_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    ultimo_dia_das_finais,
)
from app.nfe.validacao import ErroValidacaoNFe
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = "http://www.portalfiscal.inf.br/nfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
CHAVE = "52261211222333000181550010000000011000000019"
CNPJ = "11222333000181"
JUSTIFICATIVA = "mercadoria devolvida por divergencia de preco"


@pytest.fixture(scope="module")
def certificado():
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def enum_do_schema(tipo: str) -> list[str]:
    """`descEvento` do XSD oficial daquele tipo de evento."""
    raiz = etree.parse(
        str(raiz_schemas() / "nfe-manifestacao-1.00" / f"e{tipo}_v1.00.xsd")
    ).getroot()
    valores: list[str] = []
    for alvo in raiz.iter():
        if etree.QName(alvo).localname == "element" and alvo.get("name") == "descEvento":
            valores.extend(
                item.get("value") or ""
                for item in alvo.iter()
                if etree.QName(item).localname == "enumeration"
            )
    return valores


class TestMapeamentoOficial:
    @pytest.mark.parametrize("tipo", sorted(DESCRICOES))
    def test_texto_bate_com_o_schema(self, tipo: str) -> None:
        assert DESCRICOES[tipo] in enum_do_schema(tipo)

    def test_ciencia_e_210210_nao_210200(self) -> None:
        """O schema documenta 210200 = confirmação e 210210 = ciência; quase toda referência diz o contrário."""
        assert TIPO_CIENCIA == "210210"
        assert TIPO_CONFIRMACAO == "210200"
        assert "Ciencia" in DESCRICOES[TIPO_CIENCIA]
        assert "Confirmacao" in DESCRICOES[TIPO_CONFIRMACAO]


class TestEvento:
    def test_monta_ciencia(self) -> None:
        evento = montar_evento(
            chave=CHAVE,
            cnpj=CNPJ,
            tipo=TIPO_CIENCIA,
            ambiente="2",
        )
        inf = evento.find(f"{{{NS}}}infEvento")
        assert inf is not None
        assert inf.find(f"{{{NS}}}tpEvento").text == "210210"  # type: ignore[union-attr]
        assert inf.find(f"{{{NS}}}cOrgao").text == ORGAO_AMBIENTE_NACIONAL  # type: ignore[union-attr]
        assert inf.find(f"{{{NS}}}verEvento").text == "1.00"  # type: ignore[union-attr]
        assert inf.find(f"{{{NS}}}detEvento/{{{NS}}}descEvento").text == DESCRICOES[TIPO_CIENCIA]  # type: ignore[union-attr]

    def test_id_do_evento(self) -> None:
        evento = montar_evento(
            chave=CHAVE,
            cnpj=CNPJ,
            tipo=TIPO_CIENCIA,
            sequencia=2,
            ambiente="2",
        )
        identificador = evento.find(f"{{{NS}}}infEvento").get("Id")  # type: ignore[union-attr]
        assert identificador == f"ID{TIPO_CIENCIA}{CHAVE}02"

    def test_data_do_evento_no_fuso_de_brasilia(self) -> None:
        evento = montar_evento(
            chave=CHAVE,
            cnpj=CNPJ,
            tipo=TIPO_CIENCIA,
            dh_evento="2026-12-03T10:00:00-03:00",
            ambiente="2",
        )
        assert (
            evento.find(f"{{{NS}}}infEvento/{{{NS}}}dhEvento").text  # type: ignore[union-attr]
            == "2026-12-03T10:00:00-03:00"
        )

    def test_ciencia_nao_aceita_justificativa(self) -> None:
        """`xJust` fora dos eventos que o preveem é recusado pelo XSD; recusar aqui dá erro claro."""
        with pytest.raises(ErroManifestacao, match="não aceita justificativa"):
            montar_evento(
                chave=CHAVE,
                cnpj=CNPJ,
                tipo=TIPO_CIENCIA,
                justificativa=JUSTIFICATIVA,
                ambiente="2",
            )

    @pytest.mark.parametrize("tipo", [TIPO_DESCONHECIMENTO, TIPO_NAO_REALIZADA])
    def test_eventos_com_justificativa(self, tipo: str) -> None:
        evento = montar_evento(
            chave=CHAVE,
            cnpj=CNPJ,
            tipo=tipo,
            justificativa=JUSTIFICATIVA,
            ambiente="2",
        )
        assert (
            evento.find(f"{{{NS}}}infEvento/{{{NS}}}detEvento/{{{NS}}}xJust").text  # type: ignore[union-attr]
            == JUSTIFICATIVA
        )

    @pytest.mark.parametrize("tipo", [TIPO_DESCONHECIMENTO, TIPO_NAO_REALIZADA])
    def test_justificativa_curta(self, tipo: str) -> None:
        with pytest.raises(ErroManifestacao, match="15 a 255"):
            montar_evento(
                chave=CHAVE,
                cnpj=CNPJ,
                tipo=tipo,
                justificativa="curta",
                ambiente="2",
            )

    def test_justificativa_longa(self) -> None:
        with pytest.raises(ErroManifestacao, match="15 a 255"):
            montar_evento(
                chave=CHAVE,
                cnpj=CNPJ,
                tipo=TIPO_NAO_REALIZADA,
                justificativa="x" * 256,
                ambiente="2",
            )

    def test_tipo_invalido(self) -> None:
        with pytest.raises(ErroManifestacao, match="tipo de evento inválido"):
            montar_evento(
                chave=CHAVE,
                cnpj=CNPJ,
                tipo="110111",
                ambiente="2",
            )

    def test_chave_invalida(self) -> None:
        with pytest.raises(ErroManifestacao, match="44 dígitos"):
            montar_evento(
                chave="1",
                cnpj=CNPJ,
                tipo=TIPO_CIENCIA,
                ambiente="2",
            )

    def test_cnpj_invalido(self) -> None:
        with pytest.raises(ErroManifestacao, match="CNPJ"):
            montar_evento(
                chave=CHAVE,
                cnpj="123",
                tipo=TIPO_CIENCIA,
                ambiente="2",
            )

    def test_justificativa_so_e_obrigatoria_na_operacao_nao_realizada(self) -> None:
        """NT 2020.001 v1.60, H01: a 595 é do 210240; o `e210220_v1.00.xsd` traz `xJust` com `minOccurs="0"`."""
        with pytest.raises(ErroManifestacao, match="15 a 255"):
            montar_evento(chave=CHAVE, cnpj=CNPJ, tipo=TIPO_NAO_REALIZADA, ambiente="2")
        evento = montar_evento(chave=CHAVE, cnpj=CNPJ, tipo=TIPO_DESCONHECIMENTO, ambiente="2")
        assert evento.find(f".//{{{NS}}}xJust") is None

    @pytest.mark.parametrize("sequencia", [1, 2])
    def test_sequencia_ate_duas_de_cada_tipo(self, sequencia: int) -> None:
        evento = montar_evento(
            chave=CHAVE, cnpj=CNPJ, tipo=TIPO_CIENCIA, sequencia=sequencia, ambiente="2"
        )
        assert evento.findtext(f".//{{{NS}}}nSeqEvento") == str(sequencia)

    @pytest.mark.parametrize("sequencia", [0, 3])
    def test_sequencia_fora_da_faixa(self, sequencia: int) -> None:
        with pytest.raises(ErroManifestacao, match="1 a 2:"):
            montar_evento(
                chave=CHAVE,
                cnpj=CNPJ,
                tipo=TIPO_CIENCIA,
                sequencia=sequencia,
                ambiente="2",
            )

    def test_ambiente_invalido(self) -> None:
        with pytest.raises(ErroManifestacao, match="ambiente"):
            montar_evento(chave=CHAVE, cnpj=CNPJ, tipo=TIPO_CIENCIA, ambiente="3")

    def test_c_orgao_informado(self) -> None:
        evento = montar_evento(
            chave=CHAVE,
            cnpj=CNPJ,
            tipo=TIPO_CIENCIA,
            c_orgao="52",
            ambiente="2",
        )
        assert evento.find(f"{{{NS}}}infEvento/{{{NS}}}cOrgao").text == "52"  # type: ignore[union-attr]


class TestLote:
    def test_monta_envelope(self) -> None:
        evento = montar_evento(
            chave=CHAVE,
            cnpj=CNPJ,
            tipo=TIPO_CIENCIA,
            ambiente="2",
        )
        lote = montar_env_evento((evento,), id_lote="7")
        raiz = etree.fromstring(lote)
        assert raiz.find(f"{{{NS}}}idLote").text == "7"  # type: ignore[union-attr]
        assert len(raiz.findall(f"{{{NS}}}evento")) == 1

    def test_lote_vazio(self) -> None:
        with pytest.raises(ErroManifestacao, match="ao menos um evento"):
            montar_env_evento((), id_lote="1")

    def test_lote_grande_demais(self) -> None:
        evento = montar_evento(
            chave=CHAVE,
            cnpj=CNPJ,
            tipo=TIPO_CIENCIA,
            ambiente="2",
        )
        with pytest.raises(ErroManifestacao, match="no máximo 20"):
            montar_env_evento(tuple([evento] * 21), id_lote="1")

    @pytest.mark.parametrize("id_lote", ["", "abc", "1" * 16])
    def test_id_lote_invalido(self, id_lote: str) -> None:
        evento = montar_evento(
            chave=CHAVE,
            cnpj=CNPJ,
            tipo=TIPO_CIENCIA,
            ambiente="2",
        )
        with pytest.raises(ErroManifestacao, match="idLote"):
            montar_env_evento((evento,), id_lote=id_lote)

    def test_assinado_passa_no_xsd(self, certificado) -> None:
        evento = montar_evento(
            chave=CHAVE,
            cnpj=CNPJ,
            tipo=TIPO_CIENCIA,
            ambiente="2",
        )
        lote = montar_env_evento((evento,), id_lote="1")
        assinado = assinar_env_evento(lote, certificado)
        raiz = etree.fromstring(assinado)
        assinaturas = raiz.findall(f".//{{{NS_DSIG}}}Signature")
        assert len(assinaturas) == 1

    def test_assinatura_e_por_evento(self, certificado) -> None:
        """Dois eventos, duas assinaturas: o schema pede `Signature` dentro de cada `infEvento`."""
        eventos = tuple(
            montar_evento(
                chave=CHAVE,
                cnpj=CNPJ,
                tipo=tipo,
                sequencia=indice,
                ambiente="2",
            )
            for indice, tipo in enumerate((TIPO_CIENCIA, TIPO_CONFIRMACAO), start=1)
        )
        lote = montar_env_evento(eventos, id_lote="1")
        assinado = assinar_env_evento(lote, certificado)
        assert len(etree.fromstring(assinado).findall(f".//{{{NS_DSIG}}}Signature")) == 2

    def test_lote_invalido_de_schema(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="recusado pelo schema"):
            assinar_env_evento(b"<envEvento/>", None)


class TestSchemaAusente:
    def test_avisa_quando_schema_falta(self, tmp_path, monkeypatch) -> None:
        from app.nfe import manifestacao

        monkeypatch.setattr(manifestacao, "raiz_schemas", lambda: tmp_path)
        with pytest.raises(ErroValidacaoNFe, match="schema ausente"):
            manifestacao._validar(b"<envEvento/>")


class TestRetorno:
    def retorno(self, *, cstat_lote: str = "128", cstat_evento: str = "135") -> bytes:
        return (
            f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>2</tpAmb>'
            "<verAplic>AN</verAplic><cOrgao>90</cOrgao>"
            f"<cStat>{cstat_lote}</cStat><xMotivo>Lote de Evento Processado</xMotivo>"
            f'<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
            "<cOrgao>90</cOrgao>"
            f"<cStat>{cstat_evento}</cStat><xMotivo>Evento registrado</xMotivo>"
            f"<chNFe>{CHAVE}</chNFe><tpEvento>{TIPO_CIENCIA}</tpEvento>"
            "<xEvento>Ciencia da Operacao</xEvento><nSeqEvento>1</nSeqEvento>"
            "<dhRegEvento>2026-12-03T10:00:00-03:00</dhRegEvento>"
            "<nProt>135260000000003</nProt></infEvento></retEvento></retEnvEvento>"
        ).encode()

    def test_le_evento(self) -> None:
        resultado = interpretar_retorno(self.retorno())
        assert resultado.cstat_lote == "128"
        assert resultado.eventos[0]["cstat"] == "135"
        assert resultado.eventos[0]["protocolo"] == "135260000000003"
        assert resultado.registrados == 1

    @pytest.mark.parametrize("cstat", ["136", "573"])
    def test_136_e_573_contam_como_registrado(self, cstat: str) -> None:
        resultado = interpretar_retorno(self.retorno(cstat_evento=cstat))
        assert resultado.registrados == 1

    def test_recusa_nao_conta(self) -> None:
        resultado = interpretar_retorno(self.retorno(cstat_evento="574"))
        assert resultado.registrados == 0

    def test_aceita_envelope_soap(self) -> None:
        corpo = self.retorno().decode()
        envelope = (
            '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            f"{corpo}</soap:Body></soap:Envelope>"
        ).encode()
        assert interpretar_retorno(envelope).cstat_lote == "128"

    def test_aceita_elemento(self) -> None:
        assert interpretar_retorno(etree.fromstring(self.retorno())).registrados == 1

    def test_resposta_que_nao_e_evento(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="retEnvEvento"):
            interpretar_retorno(b'<retConsSitNFe xmlns="http://www.portalfiscal.inf.br/nfe"/>')

    def test_resposta_mal_formada(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="mal formada"):
            interpretar_retorno(b"<retEnvEvento")

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="DOCTYPE"):
            interpretar_retorno(
                b'<!DOCTYPE x><retEnvEvento xmlns="http://www.portalfiscal.inf.br/nfe"/>'
            )

    def test_retorno_sem_inf_evento_e_ignorado(self) -> None:
        corpo = (
            f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>2</tpAmb>'
            "<verAplic>AN</verAplic><cOrgao>90</cOrgao><cStat>128</cStat>"
            '<xMotivo>ok</xMotivo><retEvento versao="1.00"/></retEnvEvento>'
        ).encode()
        assert interpretar_retorno(corpo).eventos == ()


@pytest.mark.parametrize(
    ("autorizada_em", "ultimo"),
    [
        # Redação do Ajuste SINIEF 14/26, efeitos a partir de 01/06/2026: 90 dias.
        ("2026-06-01T00:00:00-03:00", "2026-08-30"),
        ("2026-12-01T10:00:05-03:00", "2027-03-01"),
        # Redação do Ajuste SINIEF 44/20, de 11/12/2020 a 31/05/2026: 180 dias. O dia é o de Brasília.
        ("2026-06-01T02:59:59+00:00", "2026-11-27"),
        ("2020-12-11T00:00:00-03:00", "2021-06-09"),
        # Redação original, até 10/12/2020: 90 dias.
        ("2020-12-10T23:59:59-03:00", "2021-03-10"),
    ],
)
def test_onb_220_prazo_das_finais_pela_redacao_vigente_na_autorizacao(
    autorizada_em: str, ultimo: str
) -> None:
    """Ajuste SINIEF 07/05, cl. 15ª-C, caput."""
    assert ultimo_dia_das_finais(datetime.fromisoformat(autorizada_em)).isoformat() == ultimo
