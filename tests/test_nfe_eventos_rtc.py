"""Eventos RTC (NT 2025.002): os cinco eventos do emitente, validados no XSD oficial.

O XSD foi quem ensinou a estrutura — cada falha abaixo virou correção, não suposição:

1. `descEvento` é **literal com acento** (`Informação…`), copiado da `enumeration`; sem acento o schema recusa;
2. `gConsumo`/`gPerecimento`/`gItemNaoFornecido` exigem o **atributo `nItem`** (número do item da NF-e);
3. esses grupos exigem `gControleEstoque` com quantidade e unidade — não são opcionais;
4. em `112130`, o controle de estoque exige ainda `vIBS`/`vCBS` de **estorno**.

O teste compara cada `descEvento` com a `enumeration` do schema correspondente: se o leiaute mudar, quebra aqui.
"""

from __future__ import annotations

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.schemas import raiz_schemas
from app.nfe.eventos_rtc import (
    EVENTOS,
    EVENTOS_PENDENTES,
    PASTA,
    ErroEventoRTC,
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


@pytest.fixture(autouse=True)
def _servidor_com_os_eventos_da_nt_2026_011_disponiveis(monkeypatch):
    """Relógio do servidor em 18/01/2027: os eventos 211122/211134 já existem em teste (NT 2026.011, cronograma)."""
    from datetime import datetime

    from app.nfe import eventos_rtc

    monkeypatch.setattr(
        eventos_rtc, "_agora", lambda: datetime.fromisoformat("2027-01-18T12:00:00-03:00")
    )


@pytest.fixture(scope="module")
def certificado():
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


#: O emissor declara o IBS e a CBS do evento, inclusive quando são zero.
_ZERO = {"valor_ibs": "0", "valor_cbs": "0"}
SEM_VALOR = {
    "112120": _ZERO,
    "112130": {**_ZERO, "valor_ibs_estorno": "0", "valor_cbs_estorno": "0"},
    "112140": _ZERO,
}


def evento(tipo: str, **extra: object) -> etree._Element:
    base: dict[str, object] = {
        "tipo": tipo,
        "chave": CHAVE,
        "cnpj": CNPJ,
        "uf": "GO",
        "ambiente": "2",
    }
    if tipo in {"112120", "112130", "112140"}:
        base |= {"numero_item": "1", "quantidade": "1.0000", "unidade": "UN", **SEM_VALOR[tipo]}
    if tipo == "112150":
        base |= {"data_previsao_entrega": "2026-12-20"}
    if (
        tipo == "211122"
    ):  # NT 2026.011: serviço disponível em teste a partir de 11/01/2027 (relógio fixado)
        base |= {"creditos_cbs": {"1": "10.00"}, "tipo_autor": "1"}
    if tipo == "211134":
        base |= {"ind_aceitacao": "1", "uf_autor": "GO"}
    base.update(extra)
    return montar_evento(**base)  # type: ignore[arg-type]


def enums_do_schema(tipo: str) -> list[str]:
    arquivo = raiz_schemas() / PASTA / EVENTOS[tipo][1]
    raiz = etree.parse(str(arquivo)).getroot()
    valores: list[str] = []
    for alvo in raiz.iter():
        if etree.QName(alvo).localname == "element" and alvo.get("name") == "descEvento":
            valores.extend(
                item.get("value") or ""
                for item in alvo.iter()
                if etree.QName(item).localname == "enumeration"
            )
    return valores


class TestContrato:
    @pytest.mark.parametrize("tipo", sorted(EVENTOS))
    def test_descricao_bate_com_o_schema(self, tipo: str) -> None:
        assert EVENTOS[tipo][0] in enums_do_schema(tipo)

    @pytest.mark.parametrize("tipo", sorted(EVENTOS))
    def test_lote_assinado_passa_no_xsd(self, tipo: str, certificado) -> None:
        lote = montar_env_evento((evento(tipo),), id_lote="1")
        assinado = assinar_env_evento(lote, certificado)
        assert etree.fromstring(assinado).findall(f".//{{{NS_DSIG}}}Signature")

    def test_eventos_pendentes_tem_motivo(self) -> None:
        assert EVENTOS_PENDENTES
        assert all(motivo for motivo in EVENTOS_PENDENTES.values())


class TestCamposPorTipo:
    def test_112110_ind_quitacao(self) -> None:
        raiz = evento("112110")
        det = raiz.find(f"{{{NS}}}infEvento/{{{NS}}}detEvento")
        assert det.find(f"{{{NS}}}indQuitacao").text == "1"  # type: ignore[union-attr]

    def test_112120_controle_de_estoque(self) -> None:
        det = evento("112120").find(f"{{{NS}}}infEvento/{{{NS}}}detEvento")
        consumo = det.find(f"{{{NS}}}gConsumo")  # type: ignore[union-attr]
        assert consumo.get("nItem") == "1"
        assert consumo.find(f"{{{NS}}}gControleEstoque/{{{NS}}}qtde").text == "1.0000"  # type: ignore[union-attr]

    def test_112130_estorno(self) -> None:
        det = evento("112130", valor_ibs_estorno="0.50", valor_cbs_estorno="4.50").find(
            f"{{{NS}}}infEvento/{{{NS}}}detEvento"
        )
        estoque = det.find(f"{{{NS}}}gPerecimento/{{{NS}}}gControleEstoque")  # type: ignore[union-attr]
        assert estoque.find(f"{{{NS}}}vIBS").text == "0.50"  # type: ignore[union-attr]
        assert estoque.find(f"{{{NS}}}vCBS").text == "4.50"  # type: ignore[union-attr]

    def test_112140_item(self) -> None:
        det = evento("112140").find(f"{{{NS}}}infEvento/{{{NS}}}detEvento")
        item = det.find(f"{{{NS}}}gItemNaoFornecido")  # type: ignore[union-attr]
        assert item.get("nItem") == "1"
        assert item.find(f"{{{NS}}}gControleEstoque/{{{NS}}}qNaoFornecida").text == "1.0000"  # type: ignore[union-attr]

    def test_retorno_sem_ret_evento(self) -> None:
        """Lote sem `retEvento` não explode: campos do evento ficam nulos."""
        corpo = (
            f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>2</tpAmb>'
            "<verAplic>AN</verAplic><cOrgao>52</cOrgao><cStat>128</cStat><xMotivo>ok</xMotivo>"
            "</retEnvEvento>"
        ).encode()
        resultado = interpretar_retorno(corpo)
        assert resultado.cstat_evento is None
        assert resultado.aceito is False

    def test_112150_data(self) -> None:
        det = evento("112150").find(f"{{{NS}}}infEvento/{{{NS}}}detEvento")
        assert det.find(f"{{{NS}}}dPrevEntrega").text == "2026-12-20"  # type: ignore[union-attr]

    def test_identificacao_do_evento(self) -> None:
        raiz = evento("112110", sequencia=2)
        inf = raiz.find(f"{{{NS}}}infEvento")
        assert inf.get("Id") == f"ID112110{CHAVE}02"  # type: ignore[union-attr]
        assert inf.find(f"{{{NS}}}cOrgao").text == "52"  # type: ignore[union-attr]
        # `tpAutor` fica no `detEvento`, não no `infEvento`.
        assert inf.find(f"{{{NS}}}tpAutor") is None
        assert inf.find(f"{{{NS}}}detEvento/{{{NS}}}tpAutor").text == "1"  # type: ignore[union-attr]


class TestRecusas:
    def test_tipo_pendente_diz_o_motivo(self) -> None:
        with pytest.raises(ErroEventoRTC, match=r"211110.*adquirente"):
            evento("211110")

    def test_tipo_desconhecido(self) -> None:
        with pytest.raises(ErroEventoRTC, match="desconhecido"):
            evento("999999")

    def test_chave_invalida(self) -> None:
        with pytest.raises(ErroEventoRTC, match="44 dígitos"):
            evento("112110", chave="1")

    def test_cnpj_invalido(self) -> None:
        with pytest.raises(ErroEventoRTC, match="CNPJ"):
            evento("112110", cnpj="1")

    def test_ambiente_invalido(self) -> None:
        with pytest.raises(ErroEventoRTC, match="ambiente"):
            evento("112110", ambiente="3")

    def test_sequencia_fora_da_faixa(self) -> None:
        with pytest.raises(ErroEventoRTC, match="1 a 20"):
            evento("112110", sequencia=0)

    def test_112150_sem_data(self) -> None:
        with pytest.raises(ErroEventoRTC, match="previsão de entrega"):
            montar_evento(
                tipo="112150",
                chave=CHAVE,
                cnpj=CNPJ,
                uf="GO",
                ambiente="2",
            )

    def test_sem_numero_item(self) -> None:
        with pytest.raises(ErroEventoRTC, match="nItem"):
            montar_evento(
                tipo="112120",
                chave=CHAVE,
                cnpj=CNPJ,
                uf="GO",
                quantidade="1",
                unidade="UN",
                ambiente="2",
                **_ZERO,
            )

    def test_sem_quantidade(self) -> None:
        with pytest.raises(ErroEventoRTC, match="qtde"):
            montar_evento(
                tipo="112120",
                chave=CHAVE,
                cnpj=CNPJ,
                uf="GO",
                numero_item="1",
                unidade="UN",
                ambiente="2",
                **_ZERO,
            )

    def test_quantidade_zero(self) -> None:
        with pytest.raises(ErroEventoRTC, match="maior que zero"):
            montar_evento(
                tipo="112120",
                chave=CHAVE,
                cnpj=CNPJ,
                uf="GO",
                numero_item="1",
                quantidade="0",
                unidade="UN",
                ambiente="2",
                **_ZERO,
            )

    def test_quantidade_nao_numerica(self) -> None:
        with pytest.raises(ErroEventoRTC, match="não é número"):
            montar_evento(
                tipo="112120",
                chave=CHAVE,
                cnpj=CNPJ,
                uf="GO",
                numero_item="1",
                quantidade="abc",
                unidade="UN",
                ambiente="2",
                **_ZERO,
            )

    def test_sem_unidade(self) -> None:
        with pytest.raises(ErroEventoRTC, match="unidade"):
            montar_evento(
                tipo="112120",
                chave=CHAVE,
                cnpj=CNPJ,
                uf="GO",
                numero_item="1",
                quantidade="1",
                ambiente="2",
                **_ZERO,
            )

    def test_valor_nao_numerico(self) -> None:
        with pytest.raises(ErroEventoRTC, match="não é número"):
            evento("112120", valor_ibs="abc")

    def test_valor_negativo(self) -> None:
        with pytest.raises(ErroEventoRTC, match="negativo"):
            evento("112120", valor_cbs="-1")


class TestLote:
    def test_vazio(self) -> None:
        with pytest.raises(ErroEventoRTC, match="ao menos um evento"):
            montar_env_evento((), id_lote="1")

    def test_grande_demais(self) -> None:
        with pytest.raises(ErroEventoRTC, match="no máximo 20"):
            montar_env_evento(tuple([evento("112110")] * 21), id_lote="1")

    @pytest.mark.parametrize("id_lote", ["", "abc", "1" * 16])
    def test_id_lote_invalido(self, id_lote: str) -> None:
        with pytest.raises(ErroEventoRTC, match="idLote"):
            montar_env_evento((evento("112110"),), id_lote=id_lote)

    def test_lote_misturando_tipos_recusa(self, certificado) -> None:
        """Um XSD por tipo de evento: misturar tipos impede validar o lote."""
        lote = montar_env_evento((evento("112110"), evento("112150")), id_lote="1")
        with pytest.raises(ErroEventoRTC, match="mistura tipos"):
            assinar_env_evento(lote, certificado)

    def test_det_invalido_e_recusado_pelo_schema(self) -> None:
        """`detEvento` sem os campos obrigatórios é recusado pelo XSD do tipo."""
        from app.nfe import eventos_rtc

        det = etree.Element(f"{{{NS}}}detEvento", nsmap={None: NS})
        det.set("versao", "1.00")
        with pytest.raises(ErroEventoRTC, match="recusou o detEvento"):
            eventos_rtc._validar_det(det, "e112110_v1.00.xsd")

    def test_envelope_invalido_e_recusado(self) -> None:
        from app.nfe import eventos_rtc

        with pytest.raises(ErroEventoRTC, match="envEvento recusado"):
            eventos_rtc._validar_envelope(
                b'<envEvento xmlns="http://www.portalfiscal.inf.br/nfe"/>'
            )

    def test_schema_do_envelope_ausente(self, tmp_path, monkeypatch) -> None:
        from app.nfe import eventos_rtc

        monkeypatch.setattr(eventos_rtc, "raiz_schemas", lambda: tmp_path)
        with pytest.raises(ErroEventoRTC, match="schema ausente"):
            eventos_rtc._validar_envelope(b"<x/>")

    def test_schema_ausente(self, tmp_path, monkeypatch) -> None:
        from app.nfe import eventos_rtc

        monkeypatch.setattr(eventos_rtc, "raiz_schemas", lambda: tmp_path)
        with pytest.raises(ErroEventoRTC, match="schema ausente"):
            eventos_rtc._validar_det(etree.Element("x"), "e112110_v1.00.xsd")


class TestRetorno:
    def retorno(self, *, cstat_lote: str = "128", cstat_evento: str = "135") -> bytes:
        interno = (
            f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>2</tpAmb>'
            "<verAplic>AN</verAplic><cOrgao>52</cOrgao>"
            f"<cStat>{cstat_lote}</cStat><xMotivo>Lote processado</xMotivo>"
            f'<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
            f"<cOrgao>52</cOrgao><cStat>{cstat_evento}</cStat><xMotivo>Evento registrado</xMotivo>"
            f"<chNFe>{CHAVE}</chNFe><tpEvento>112110</tpEvento><nSeqEvento>1</nSeqEvento>"
            "<nProt>152260000000001</nProt></infEvento></retEvento></retEnvEvento>"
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

    def test_573_tambem_aceito(self) -> None:
        assert interpretar_retorno(self.retorno(cstat_evento="573")).aceito is True

    def test_recusa(self) -> None:
        assert interpretar_retorno(self.retorno(cstat_evento="574")).aceito is False

    def test_lote_recusado(self) -> None:
        assert interpretar_retorno(self.retorno(cstat_lote="999")).aceito is False

    def test_aceita_elemento_raiz(self) -> None:
        raiz = etree.fromstring(self.retorno())
        corpo = raiz.find("{http://www.w3.org/2003/05/soap-envelope}Body")
        assert interpretar_retorno(corpo[0]).aceito is True  # type: ignore[index]

    def test_nao_e_retorno(self) -> None:
        with pytest.raises(ErroEventoRTC, match="retEnvEvento"):
            interpretar_retorno(b'<retConsSitNFe xmlns="http://www.portalfiscal.inf.br/nfe"/>')

    def test_mal_formada(self) -> None:
        with pytest.raises(ErroEventoRTC, match="mal formada"):
            interpretar_retorno(b"<retEnvEvento")

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroEventoRTC, match="DOCTYPE"):
            interpretar_retorno(
                b'<!DOCTYPE x><retEnvEvento xmlns="http://www.portalfiscal.inf.br/nfe"/>'
            )
