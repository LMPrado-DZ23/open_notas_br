"""EPEC (110140): montagem, assinatura, validação no XSD oficial e leitura do retorno.

O teste que mais importa é o **XSD do portal**: o lote assinado precisa ser aceito por `envEPEC_v1.00.xsd`, baixado
do portal da NF-e. Foi ele que mostrou, na primeira tentativa, que `vNF`/`vICMS`/`vST` ficam **dentro de `dest`**,
não no nível de `detEvento` — a ordem e a hierarquia não são óbvias e não se adivinham.
"""

from __future__ import annotations

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfe.epec import (
    DESC_EVENTO,
    PASTA,
    TIPO_EVENTO,
    ErroEPEC,
    ResultadoEPEC,
    assinar_env_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
)
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = "http://www.portalfiscal.inf.br/nfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
CHAVE = "52261211222333000181550010000000011000000019"
CNPJ = "11222333000181"
DEST = "98765432000110"


@pytest.fixture(scope="module")
def certificado():
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def evento(**extra: object) -> etree._Element:
    base: dict[str, object] = {
        "chave": CHAVE,
        "cnpj": CNPJ,
        "uf": "GO",
        "ie": "1234567890",
        "valor_nf": "1500.00",
        "dest_uf": "SP",
        "dest_cnpj": DEST,
        "ambiente": "2",
    }
    base.update(extra)
    return montar_evento(**base)  # type: ignore[arg-type]


class TestSchemaOficial:
    def test_schemas_do_epec_estao_no_repositorio(self) -> None:
        from app.core.schemas import raiz_schemas

        assert (raiz_schemas() / PASTA / "envEPEC_v1.00.xsd").is_file()
        assert (raiz_schemas() / PASTA / "e110140_v1.00.xsd").is_file()

    def test_lote_assinado_passa_no_xsd(self, certificado) -> None:
        lote = montar_env_evento((evento(),), id_lote="1")
        assinado = assinar_env_evento(lote, certificado)
        assert etree.fromstring(assinado).findall(f".//{{{NS_DSIG}}}Signature")

    def test_valores_ficam_dentro_de_dest(self, certificado) -> None:
        """`vNF` no nível de `detEvento` é recusado pelo schema — o teste fixa a hierarquia certa."""
        raiz = etree.fromstring(
            assinar_env_evento(montar_env_evento((evento(),), id_lote="1"), certificado)
        )
        inf = raiz.find(f"{{{NS}}}evento/{{{NS}}}infEvento")
        det = inf.find(f"{{{NS}}}detEvento")  # type: ignore[union-attr]
        assert det.find(f"{{{NS}}}vNF") is None
        assert det.find(f"{{{NS}}}dest/{{{NS}}}vNF").text == "1500.00"  # type: ignore[union-attr]

    def test_desc_evento_e_epec(self) -> None:
        raiz = montar_env_evento((evento(),), id_lote="1")
        assert DESC_EVENTO.encode() in raiz
        assert TIPO_EVENTO.encode() in raiz


class TestEvento:
    def test_identificacao(self) -> None:
        raiz = evento(sequencia=2)
        inf = raiz.find(f"{{{NS}}}infEvento")
        assert inf.get("Id") == f"ID{TIPO_EVENTO}{CHAVE}02"  # type: ignore[union-attr]
        assert inf.find(f"{{{NS}}}cOrgao").text == "52"  # type: ignore[union-attr]
        assert inf.find(f"{{{NS}}}tpEvento").text == TIPO_EVENTO  # type: ignore[union-attr]

    def test_destinatario_cpf(self) -> None:
        raiz = evento(dest_cnpj=None, dest_cpf="12345678901")
        dest = raiz.find(f"{{{NS}}}infEvento/{{{NS}}}detEvento/{{{NS}}}dest")
        assert dest.find(f"{{{NS}}}CPF").text == "12345678901"  # type: ignore[union-attr]

    def test_ie_do_destinatario(self) -> None:
        raiz = evento(dest_ie="9876543210")
        dest = raiz.find(f"{{{NS}}}infEvento/{{{NS}}}detEvento/{{{NS}}}dest")
        assert dest.find(f"{{{NS}}}IE").text == "9876543210"  # type: ignore[union-attr]

    def test_valores_arredondados(self) -> None:
        raiz = evento(valor_nf="10.005", valor_icms="1.239", valor_st=0)
        dest = raiz.find(f"{{{NS}}}infEvento/{{{NS}}}detEvento/{{{NS}}}dest")
        assert dest.find(f"{{{NS}}}vNF").text == "10.01"  # type: ignore[union-attr]
        assert dest.find(f"{{{NS}}}vICMS").text == "1.24"  # type: ignore[union-attr]
        assert dest.find(f"{{{NS}}}vST").text == "0.00"  # type: ignore[union-attr]

    def test_tp_nf_entrada(self) -> None:
        raiz = evento(tp_nf="0")
        det = raiz.find(f"{{{NS}}}infEvento/{{{NS}}}detEvento")
        assert det.find(f"{{{NS}}}tpNF").text == "0"  # type: ignore[union-attr]

    def test_datas_informadas(self) -> None:
        raiz = evento(dh_emi="2026-12-03T10:00:00-03:00", dh_evento="2026-12-03T11:00:00-03:00")
        inf = raiz.find(f"{{{NS}}}infEvento")
        assert inf.find(f"{{{NS}}}dhEvento").text == "2026-12-03T11:00:00-03:00"  # type: ignore[union-attr]

    @pytest.mark.parametrize(
        ("campo", "valor", "mensagem"),
        [
            ("chave", "123", "44 dígitos"),
            ("cnpj", "123", "CNPJ do autor"),
            ("ie", "  ", "IE do autor"),
            ("tp_nf", "2", "tpNF"),
            ("ambiente", "3", "ambiente"),
            ("sequencia", 0, "1 a 20"),
            ("dest_cnpj", "123", "CNPJ do destinatário"),
        ],
    )
    def test_recusas(self, campo: str, valor: object, mensagem: str) -> None:
        with pytest.raises(ErroEPEC, match=mensagem):
            evento(**{campo: valor})

    def test_cpf_invalido(self) -> None:
        with pytest.raises(ErroEPEC, match="CPF do destinatário"):
            evento(dest_cnpj=None, dest_cpf="123")

    def test_sem_identificador_do_destinatario(self) -> None:
        with pytest.raises(ErroEPEC, match="exatamente um identificador"):
            evento(dest_cnpj=None)

    def test_dois_identificadores(self) -> None:
        with pytest.raises(ErroEPEC, match="exatamente um identificador"):
            evento(dest_cpf="12345678901")

    def test_valor_nao_numerico(self) -> None:
        with pytest.raises(ErroEPEC, match="não é número"):
            evento(valor_nf="abc")

    def test_valor_negativo(self) -> None:
        with pytest.raises(ErroEPEC, match="negativo"):
            evento(valor_nf="-1")


class TestLote:
    def test_vazio(self) -> None:
        with pytest.raises(ErroEPEC, match="ao menos um evento"):
            montar_env_evento((), id_lote="1")

    def test_grande_demais(self) -> None:
        with pytest.raises(ErroEPEC, match="no máximo 20"):
            montar_env_evento(tuple([evento()] * 21), id_lote="1")

    @pytest.mark.parametrize("id_lote", ["", "abc", "1" * 16])
    def test_id_lote_invalido(self, id_lote: str) -> None:
        with pytest.raises(ErroEPEC, match="idLote"):
            montar_env_evento((evento(),), id_lote=id_lote)

    def test_lote_nao_assinado_nao_valida(self) -> None:
        """Sem assinatura o lote é inválido por definição: o XSD exige `Signature` em cada evento."""
        with pytest.raises(ErroEPEC, match="recusou o XML"):
            assinar_env_evento(b"<envEvento/>", None)

    def test_schema_ausente(self, tmp_path, monkeypatch) -> None:
        from app.nfe import epec

        monkeypatch.setattr(epec, "raiz_schemas", lambda: tmp_path)
        with pytest.raises(ErroEPEC, match="schema ausente"):
            epec._validar(b"<envEvento/>", "envEPEC_v1.00.xsd")


class TestRetorno:
    def retorno(
        self,
        *,
        cstat_lote: str = "128",
        cstat_evento: str = "136",
        chave: str = CHAVE,
        tp_evento: str = TIPO_EVENTO,
    ) -> bytes:
        interno = (
            f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>2</tpAmb>'
            "<verAplic>AN</verAplic><cOrgao>52</cOrgao>"
            f"<cStat>{cstat_lote}</cStat><xMotivo>Lote processado</xMotivo>"
            f'<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
            f"<cOrgao>52</cOrgao><cStat>{cstat_evento}</cStat><xMotivo>Evento registrado</xMotivo>"
            f"<chNFe>{chave}</chNFe><tpEvento>{tp_evento}</tpEvento>"
            "<nSeqEvento>1</nSeqEvento><nProt>152260000000001</nProt>"
            "</infEvento></retEvento></retEnvEvento>"
        )
        return (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            + interno.encode()
            + b"</soap:Body></soap:Envelope>"
        )

    def test_aceito(self) -> None:
        resultado = interpretar_retorno(self.retorno())
        assert resultado.aceito is True
        assert resultado.protocolo == "152260000000001"
        assert resultado.chave == CHAVE
        assert resultado.tp_evento == TIPO_EVENTO

    def test_135_nao_e_sucesso_do_epec(self) -> None:
        """MOC 7.0 §5.12.4: o EPEC "somente é autorizado se não existir uma NF-e", logo nunca volta 135."""
        assert interpretar_retorno(self.retorno(cstat_evento="135")).aceito is False

    def test_573_tambem_aceito(self) -> None:
        assert interpretar_retorno(self.retorno(cstat_evento="573")).aceito is True

    def test_recusa_nao_aceito(self) -> None:
        assert interpretar_retorno(self.retorno(cstat_evento="574")).aceito is False

    def test_lote_recusado(self) -> None:
        assert interpretar_retorno(self.retorno(cstat_lote="999")).aceito is False

    def test_evento_diferente_de_epec_nao_e_aceito(self) -> None:
        assert interpretar_retorno(self.retorno(tp_evento="110111")).aceito is False

    def test_sem_chnfe_no_retorno_continua_aceito(self) -> None:
        """`chNFe` é opcional em `retEvento/infEvento` (leiauteEPEC_v1.00.xsd, minOccurs=0): quem conhece a chave
        enviada é que confere a igualdade (`app.contingencia.nfe.registrar_epec`)."""
        resultado = ResultadoEPEC(
            cstat_lote="128",
            motivo_lote="Lote processado",
            cstat_evento="136",
            motivo_evento="Evento registrado",
            protocolo="152260000000001",
            tp_evento=TIPO_EVENTO,
        )
        assert resultado.aceito is True

    def test_aceita_elemento_ja_na_raiz(self) -> None:
        """Resposta desenvelopada pelo cliente SOAP chega como `retEnvEvento` na raiz."""
        raiz = etree.fromstring(self.retorno())
        corpo = raiz.find("{http://www.w3.org/2003/05/soap-envelope}Body")
        interno = corpo[0]  # type: ignore[index]
        assert interpretar_retorno(interno).aceito is True

    def test_aceita_elemento(self) -> None:
        raiz = etree.fromstring(self.retorno())
        assert interpretar_retorno(raiz).cstat_lote == "128"

    def test_nao_e_retorno(self) -> None:
        with pytest.raises(ErroEPEC, match="retEnvEvento"):
            interpretar_retorno(b'<retConsSitNFe xmlns="http://www.portalfiscal.inf.br/nfe"/>')

    def test_mal_formada(self) -> None:
        with pytest.raises(ErroEPEC, match="mal formada"):
            interpretar_retorno(b"<retEnvEvento")

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroEPEC, match="DOCTYPE"):
            interpretar_retorno(
                b'<!DOCTYPE x><retEnvEvento xmlns="http://www.portalfiscal.inf.br/nfe"/>'
            )


def test_epec_aceita_sequencia_maxima() -> None:
    evento = montar_evento(
        chave=CHAVE,
        cnpj=CNPJ,
        uf="GO",
        ie="123456789",
        valor_nf="10.00",
        dest_uf="GO",
        dest_cnpj=DEST,
        sequencia=20,
        ambiente="2",
    )
    assert evento.findtext(".//{http://www.portalfiscal.inf.br/nfe}nSeqEvento") == "20"
