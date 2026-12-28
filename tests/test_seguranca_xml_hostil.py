"""XML hostil na resposta do autorizador e na entrada do cliente (E9, classe 2).

O que já estava provado em outros módulos: cada `interpretar_retorno` recusa `DOCTYPE` quando recebe
**bytes** (`test_nfe_consulta.py`, `test_nfe_evento.py`, `test_nfe_dfe.py` etc.), e o `parse_seguro` da
biblioteca recusa DTD/entidade (`test_xml_util.py`).

A lacuna que este módulo fecha: no caminho de produção, a resposta passa **antes** pelo
`ClienteSefaz.chamar`, que desmonta o envelope SOAP (`soap.desenvelopar`) e entrega ao intérprete o
**elemento já parseado** — e o intérprete só olha `DOCTYPE` quando recebe bytes. O envelope era lido
com o parser padrão do lxml, que expande entidade interna: um autorizador hostil (ou um intermediário)
fabricava o conteúdo do retorno pelo DTD. Aqui se prova, pelas rotas reais, que:

- resposta com `DOCTYPE` (entidade interna, entidade externa, bomba de entidades) é recusada antes
  de qualquer leitura, e nunca vira sucesso;
- resposta fora do leiaute vira erro de autorizador mapeado (não 500);
- arquivo enviado pelo cliente com XXE ou bomba é recusado com 422.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import pytest
from app.core import servicos_soap
from app.nfe.soap import ErroSOAP, desenvelopar, extrair_falha
from app.nfe.transporte import ClienteSefaz, ErroTransporte

from tests import seguranca_rotas
from tests.seguranca_rotas import CASOS, _chamar

#: Fixture do cenário A/B (definida no módulo de apoio, exposta aqui para o pytest achar).
cenario = seguranca_rotas.cenario

NS_NFE = "http://www.portalfiscal.inf.br/nfe"
ENVELOPE = '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
FIM = "</soap:Body></soap:Envelope>"
MARCA = "SEGREDO-DO-SERVIDOR-E9"


@pytest.fixture(scope="module")
def arquivo_local() -> str:
    """Arquivo do "servidor" que a entidade externa tenta ler."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(MARCA)
    return Path(f.name).resolve().as_uri()


def _dtd(entidades: str, raiz: str = "soap:Envelope") -> str:
    return f'<?xml version="1.0"?><!DOCTYPE {raiz} [{entidades}]>'


def _bomba() -> str:
    niveis = ['<!ENTITY a0 "lollollollol">']
    niveis += [f'<!ENTITY a{i} "{f"&a{i - 1};" * 10}">' for i in range(1, 10)]
    return "".join(niveis)


def _ret_cons_sit(chave: str, cstat: str) -> str:
    return (
        f'<retConsSitNFe xmlns="{NS_NFE}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Autorizado o uso da NF-e</xMotivo><cUF>52</cUF>"
        f"<chNFe>{chave}</chNFe>"
        f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chNFe>{chave}</chNFe><dhRecbto>2026-12-02T10:00:01-03:00</dhRecbto>"
        f"<nProt>135260000000001</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
        f"<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe></retConsSitNFe>"
    )


def _respostas(chave: str, uri: str) -> dict[str, bytes]:
    """Respostas hostis do autorizador, todas para a chave pedida (para não cair só na checagem de chave)."""
    return {
        # Conteúdo fabricado pelo DTD: `&ok;` vira "100" — autorizado — se o DTD for honrado.
        "dtd_interno": (
            _dtd('<!ENTITY ok "100">') + ENVELOPE + _ret_cons_sit(chave, "&ok;") + FIM
        ).encode(),
        "entidade_externa": (
            _dtd(f'<!ENTITY x SYSTEM "{uri}">')
            + ENVELOPE
            + _ret_cons_sit(chave, "100").replace("Autorizado o uso", "&x;", 1)
            + FIM
        ).encode(),
        "bomba": (_dtd(_bomba()) + ENVELOPE + _ret_cons_sit(chave, "&a9;") + FIM).encode(),
        "raiz_errada": (
            f'{ENVELOPE}<retEnviNFe xmlns="{NS_NFE}" versao="4.00"><cStat>999</cStat>'
            f"<xMotivo>sonda</xMotivo></retEnviNFe>{FIM}"
        ).encode(),
        "nao_xml": b"<html><body>502 Bad Gateway</body",
    }


class _DubleHostil:
    """Responde, para qualquer pedido, a resposta hostil escolhida — ecoando a chave pedida."""

    def __init__(self, uri: str) -> None:
        self.uri = uri
        self.caso = "raiz_errada"
        self.chamadas = 0

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas += 1
        achada = re.search(rb"<ch(?:NFe|CTe)>(\d{44})<", corpo)
        chave = achada.group(1).decode() if achada else "0" * 44
        return _respostas(chave, self.uri)[self.caso]


# ---------------------------------------------------------------------------
# Camada SOAP: o envelope do autorizador
# ---------------------------------------------------------------------------


class TestEnvelope:
    @pytest.mark.parametrize("caso", ["dtd_interno", "entidade_externa", "bomba"])
    def test_desenvelopar_recusa_dtd_antes_de_ler(self, arquivo_local, caso) -> None:
        resposta = _respostas("5" * 44, arquivo_local)[caso]
        with pytest.raises(ErroSOAP, match="DOCTYPE"):
            desenvelopar(resposta, servicos_soap.NFE_CONSULTA_PROTOCOLO)

    @pytest.mark.parametrize("caso", ["dtd_interno", "entidade_externa", "bomba"])
    def test_fault_com_dtd_nao_e_lido_como_fault(self, arquivo_local, caso) -> None:
        resposta = _respostas("5" * 44, arquivo_local)[caso].replace(
            b"<retConsSitNFe",
            b"<soap:Fault><soap:Reason><soap:Text>x</soap:Text></soap:Reason>"
            b"</soap:Fault><retConsSitNFe",
        )
        assert extrair_falha(resposta) is None

    def test_entidade_sem_dtd_nao_e_resolvida(self) -> None:
        """Referência a entidade não declarada é XML inválido, não texto vazio aceito."""
        with pytest.raises(ErroSOAP, match="não é XML"):
            desenvelopar(
                f"{ENVELOPE}<r>&x;</r>{FIM}".encode(), servicos_soap.NFE_CONSULTA_PROTOCOLO
            )

    async def test_cliente_sefaz_trata_dtd_como_resposta_inesperada(self, arquivo_local) -> None:
        duble = _DubleHostil(arquivo_local)
        duble.caso = "dtd_interno"

        with pytest.raises(ErroTransporte, match="DOCTYPE"):
            await ClienteSefaz(duble).chamar(
                url="https://autorizador.invalido/ws",
                xml_fiscal=f'<consSitNFe xmlns="{NS_NFE}"><chNFe>{"5" * 44}</chNFe></consSitNFe>'.encode(),
                servico=servicos_soap.NFE_CONSULTA_PROTOCOLO,
            )

    def test_envelope_legitimo_continua_lido(self) -> None:
        elemento = desenvelopar(
            (ENVELOPE + _ret_cons_sit("5" * 44, "100") + FIM).encode(),
            servicos_soap.NFE_CONSULTA_PROTOCOLO,
        )
        assert elemento.findtext(f"{{{NS_NFE}}}cStat") == "100"


# ---------------------------------------------------------------------------
# Rotas que falam com o autorizador
# ---------------------------------------------------------------------------

#: Rotas em que a chamada do próprio tenant chega ao autorizador sem depender de documento local.
ROTAS_AUTORIZADOR = [
    "GET /v1/nfce/{chave}/situacao",
    "GET /v1/nfe/{chave}/situacao",
    "GET /v1/transportes/consulta",
    "POST /v1/nfe/recibos/{recibo}",
    "POST /v1/nfe/{chave}/eventos-rtc",
    "POST /v1/nfe/{chave}/manifestar",
]


@pytest.fixture
def duble_hostil(app_teste, arquivo_local, cenario) -> _DubleHostil:
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    duble = _DubleHostil(arquivo_local)
    import importlib
    import pkgutil

    import app.api.v1 as pacote

    for info in pkgutil.iter_modules(pacote.__path__):
        modulo = importlib.import_module(f"app.api.v1.{info.name}")
        for nome in dir(modulo):
            if nome.startswith("obter_transporte"):
                app_teste.dependency_overrides[getattr(modulo, nome)] = lambda: duble
    return duble


class TestRotas:
    @pytest.mark.parametrize("caso", ["dtd_interno", "entidade_externa", "bomba", "raiz_errada"])
    @pytest.mark.parametrize("rota", ROTAS_AUTORIZADOR)
    async def test_resposta_hostil_nao_vira_sucesso_nem_500(
        self, cliente, cenario, duble_hostil, rota, caso
    ) -> None:
        duble_hostil.caso = caso
        alvo = CASOS[rota]
        ident = cenario["ids"][alvo.recurso][1]

        resposta = await _chamar(cliente, rota, alvo, ident, cenario["cab_b"])

        assert duble_hostil.chamadas >= 1, f"{rota}: o pedido nem chegou ao autorizador"
        assert resposta.status_code != 500, f"{rota} [{caso}]: {resposta.text}"
        # Resposta hostil nunca pode ser lida como sucesso, nem devolver o conteúdo da entidade.
        assert resposta.status_code >= 400, f"{rota} [{caso}]: {resposta.text}"
        assert MARCA not in resposta.text

    async def test_situacao_com_dtd_nao_autoriza_pela_entidade(
        self, cliente, cenario, duble_hostil
    ) -> None:
        """O ataque concreto: `<cStat>&ok;</cStat>` com `ok = 100` não pode virar "autorizada"."""
        duble_hostil.caso = "dtd_interno"
        chave = cenario["ids"]["nfe"][1]

        resposta = await cliente.get(
            f"/v1/nfe/{chave}/situacao", params={"uf": "GO"}, headers=cenario["cab_b"]
        )

        assert duble_hostil.chamadas >= 1  # retentativa: resposta inesperada é transitória
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"


# ---------------------------------------------------------------------------
# Entrada do cliente: XML enviado para gerar representação
# ---------------------------------------------------------------------------


class TestEntradaDoCliente:
    @pytest.mark.parametrize("formato", ["danfe", "danfe_simplificado", "etiquetas", "danfse"])
    @pytest.mark.parametrize("caso", ["entidade_externa", "bomba", "dtd_interno"])
    async def test_upload_com_dtd_e_recusado(
        self, cliente, cenario, arquivo_local, formato, caso
    ) -> None:
        entidades = {
            "entidade_externa": f'<!ENTITY x SYSTEM "{arquivo_local}">',
            "bomba": _bomba(),
            "dtd_interno": '<!ENTITY x "interno">',
        }[caso]
        referencia = "&a9;" if caso == "bomba" else "&x;"
        xml = (
            _dtd(entidades, raiz="nfeProc")
            + f'<nfeProc xmlns="{NS_NFE}" versao="4.00"><NFe><infNFe Id="NFe{"5" * 44}">'
            + f"<ide><natOp>{referencia}</natOp></ide></infNFe></NFe></nfeProc>"
        ).encode()

        resposta = await cliente.post(
            "/v1/representacoes",
            params={"formato": formato},
            files={"arquivo": ("nota.xml", xml, "application/xml")},
            headers=cenario["cab_b"],
        )

        assert resposta.status_code == 422, resposta.text
        assert MARCA not in resposta.text


# ---------------------------------------------------------------------------
# XSW no ponto que verifica a assinatura da NF-e autorizada (reconciliação)
# ---------------------------------------------------------------------------
# O NFS-e já tem a sua bateria (`test_xsw_assinatura.py`) e o verificador de NF-e tem mutações
# estruturais com assinatura de mentira (`test_nfeproc_verificacao_unit.py`). Aqui a assinatura é
# **real** e o ataque é o clássico: a cópia legítima assinada fica escondida em outro ponto, com
# atributo de id que o `signxml` também resolve (`ID`, ou `Id` com prefixo), e o `infNFe` que o negócio
# lê é adulterado.


def _procnfe_assinado(
    certificado=None, *, recebido: str = "2026-12-02T10:00:01-03:00"
) -> tuple[bytes, str]:
    from app.nfe.assinatura import assinar_nfe
    from app.nfe.gerador import gerar_nfe
    from app.nfe.pedido import PedidoNfeIn, montar_nota
    from app.nfe.reconciliacao import montar_procnfe
    from lxml import etree

    from tests.test_nfe_pedido import PEDIDO, _certificado

    nota = montar_nota(PedidoNfeIn.model_validate(PEDIDO), numero=1, serie=1)
    assinada = assinar_nfe(gerar_nfe(nota), certificado or _certificado())
    raiz = etree.fromstring(assinada)
    chave = raiz.find(f".//{{{NS_NFE}}}infNFe").get("Id")[3:]
    digest = raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}DigestValue")
    protocolo = (
        f'<protNFe xmlns="{NS_NFE}" versao="4.00"><infProt>'
        f"<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><chNFe>{chave}</chNFe>"
        f"<dhRecbto>{recebido}</dhRecbto><nProt>135260000000001</nProt>"
        f"<digVal>{digest}</digVal><cStat>100</cStat>"
        f"<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    ).encode()
    return montar_procnfe(assinada, protocolo), chave


class _SchemaAceito:
    def assertValid(self, raiz) -> None:
        return None


class TestXswNfe:
    def test_procnfe_legitimo_verifica(self) -> None:
        from app.nfe.nfeproc_verificacao import verificar_nfeproc

        proc, chave = _procnfe_assinado()
        assert verificar_nfeproc(proc, chave_esperada=chave, tp_amb_esperado="2").chave == chave

    @pytest.mark.parametrize("atributo", ["ID", "{urn:atacante}Id", "id"])
    @pytest.mark.parametrize(
        ("esconderijo", "motivos"),
        [
            ("protNFe", {"assinatura", "estrutura"}),
            # Dentro do `infProt`, o `tpAmb` aninhado da cópia já recusa antes da assinatura.
            ("infProt", {"ambiente_divergente"}),
        ],
    )
    def test_copia_assinada_escondida_com_outro_id_nao_valida_o_adulterado(
        self, monkeypatch, atributo: str, esconderijo: str, motivos: set[str]
    ) -> None:
        import copy

        from app.nfe.nfeproc_verificacao import NfeProcInvalido, verificar_nfeproc
        from lxml import etree

        # XSD fora do caminho: a defesa provada aqui é a amarração assinatura -> elemento lido.
        monkeypatch.setitem(
            verificar_nfeproc.__globals__, "_schema_proc", lambda caminho: _SchemaAceito()
        )
        proc, chave = _procnfe_assinado()
        raiz = etree.fromstring(proc)
        inf = raiz.find(f".//{{{NS_NFE}}}infNFe")

        escondida = copy.deepcopy(inf)
        del escondida.attrib["Id"]
        escondida.set(atributo, f"NFe{chave}")
        raiz.find(f".//{{{NS_NFE}}}{esconderijo}").append(escondida)
        inf.find(f".//{{{NS_NFE}}}vProd").text = "1.00"  # o adulterado, que o negócio leria

        with pytest.raises(NfeProcInvalido) as erro:
            verificar_nfeproc(etree.tostring(raiz), chave_esperada=chave, tp_amb_esperado="2")
        assert erro.value.motivo in motivos
