"""Consulta de MDF-e não encerrados (`MDFeConsNaoEnc`, MOC MDF-e 3.00b §4.4): leiaute e rota.

Pedido e retornos sintéticos validados nos XSD oficiais (`consMDFeNaoEnc_v3.00.xsd` e
`retConsMDFeNaoEnc_v3.00.xsd`): com manifestos em aberto (111), sem nenhum (112) e rejeição (213, regra H04).
Nada fala com a SEFAZ: o transporte é o dublê de `autorizador_falso`.
"""

from __future__ import annotations

import pytest
from app.api.v1 import transportes_mdfe_nao_encerrados as rota
from app.mdfe import consulta_nao_encerrados as cne
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte
from lxml import etree

from tests.mdfe_consultas_comum import NS_MDFE, autorizador_falso, catalogo_mdfe, envelope
from tests.test_fase2_certificado import CNPJ

__all__ = ["autorizador_falso", "catalogo_mdfe"]

CHAVE_1 = "52261211222333000181580010000000011234567890"
CHAVE_2 = "52261211222333000181580010000000021234567891"
URL_HOMOLOGACAO = "https://mdfe-homologacao.svrs.rs.gov.br/ws/MDFeConsNaoEnc/MDFeConsNaoEnc.asmx"


def ret_nao_enc(cstat: str = "111", motivo: str = "Consulta MDF-e nao encerrados", *chaves) -> str:
    itens = "".join(
        f"<infMDFe><chMDFe>{chave}</chMDFe><nProt>9{indice:014d}</nProt></infMDFe>"
        for indice, chave in enumerate(chaves, start=1)
    )
    return (
        f'<retConsMDFeNaoEnc xmlns="{NS_MDFE}" versao="3.00"><tpAmb>2</tpAmb>'
        f"<verAplic>RS20261201</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
        f"<cUF>43</cUF>{itens}</retConsMDFeNaoEnc>"
    )


LOCALIZADOS = ret_nao_enc("111", "Consulta MDF-e nao encerrados", CHAVE_1, CHAVE_2)
NENHUM = ret_nao_enc("112", "Consulta MDF-e nao encerrados nao localizado")
REJEICAO = ret_nao_enc("213", "Rejeicao: CNPJ-Base do Emitente difere do CNPJ-Base do Certificado")


class TestLeiaute:
    def test_pedido_valido_no_xsd_com_o_xserv_fixo(self) -> None:
        xml = cne.montar_cons_nao_enc(cnpj=CNPJ, ambiente="1")
        cne.validar(xml, arquivo=cne.SCHEMA_PEDIDO)
        raiz = etree.fromstring(xml)
        assert raiz.tag == f"{{{NS_MDFE}}}consMDFeNaoEnc" and raiz.get("versao") == "3.00"
        assert raiz.findtext(f"{{{NS_MDFE}}}xServ") == "CONSULTAR NÃO ENCERRADOS"
        assert raiz.findtext(f"{{{NS_MDFE}}}tpAmb") == "1"
        assert raiz.findtext(f"{{{NS_MDFE}}}CNPJ") == CNPJ

    def test_cnpj_fora_do_padrao_recusado_pelo_xsd(self) -> None:
        with pytest.raises(cne.ErroConsultaNaoEncerrados, match="consMDFeNaoEnc"):
            cne.montar_cons_nao_enc(cnpj="123", ambiente="2")

    def test_ambiente_invalido(self) -> None:
        with pytest.raises(cne.ErroConsultaNaoEncerrados, match="ambiente"):
            cne.montar_cons_nao_enc(cnpj=CNPJ, ambiente="3")

    @pytest.mark.parametrize("retorno", [LOCALIZADOS, NENHUM, REJEICAO])
    def test_retornos_sinteticos_sao_validos_no_xsd(self, retorno) -> None:
        cne.validar(retorno.encode(), arquivo=cne.SCHEMA_RETORNO)

    def test_retorno_fora_do_xsd_e_detectado(self) -> None:
        with pytest.raises(cne.ErroConsultaNaoEncerrados, match="retConsMDFeNaoEnc"):
            cne.validar(ret_nao_enc("111", "x", "123").encode(), arquivo=cne.SCHEMA_RETORNO)

    def test_com_manifestos_em_aberto(self) -> None:
        resultado = cne.interpretar_retorno(LOCALIZADOS.encode())
        assert resultado.situacao == "localizados"
        assert resultado.uf == "43" and resultado.ambiente == "2"
        assert [(m.chave, m.protocolo) for m in resultado.manifestos] == [
            (CHAVE_1, "900000000000001"),
            (CHAVE_2, "900000000000002"),
        ]

    def test_sem_manifesto_em_aberto(self) -> None:
        resultado = cne.interpretar_retorno(envelope(NENHUM))
        assert resultado.situacao == "nenhum"
        assert resultado.manifestos == ()

    def test_rejeicao(self) -> None:
        resultado = cne.interpretar_retorno(etree.fromstring(REJEICAO.encode()))
        assert resultado.situacao == "rejeitado"
        assert resultado.cstat == "213"
        assert "CNPJ-Base" in (resultado.motivo or "")

    @pytest.mark.parametrize(
        ("bruto", "mensagem"),
        [
            (b'<!DOCTYPE x [<!ENTITY a "b">]><x/>', "DOCTYPE"),
            (b"<nao fecha", "mal formada"),
            (b'<retConsSitMDFe xmlns="http://www.portalfiscal.inf.br/mdfe"/>', "não é"),
            (
                f'<retConsMDFeNaoEnc xmlns="{NS_MDFE}"><xMotivo>x</xMotivo></retConsMDFeNaoEnc>'.encode(),
                "sem cStat",
            ),
            (
                f'<retConsMDFeNaoEnc xmlns="{NS_MDFE}"><cStat>111</cStat>'
                f"<infMDFe><chMDFe>{CHAVE_1}</chMDFe></infMDFe></retConsMDFeNaoEnc>".encode(),
                "sem chMDFe ou nProt",
            ),
        ],
    )
    def test_resposta_ilegivel(self, bruto, mensagem) -> None:
        with pytest.raises(cne.ErroConsultaNaoEncerrados, match=mensagem):
            cne.interpretar_retorno(bruto)

    def test_constantes_do_servico_conferem_com_o_moc(self) -> None:
        """MOC 3.00b §4.4 (serviço MDFeConsNaoEnc, método mdfeConsNaoEnc) e §3.2.2 (mdfeDadosMsg, SOAP 1.2)."""
        assert cne.SERVICO.ns_servico == "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeConsNaoEnc"
        assert f"{cne.SERVICO.ns_servico}/mdfeConsNaoEnc" == cne.SERVICO.acao
        assert (cne.SERVICO.elemento_dados, cne.SERVICO.soap_versao) == ("mdfeDadosMsg", "1.2")


ROTA = "/v1/transportes/mdfe/nao-encerrados"


class TestRota:
    async def test_localizados(self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso):
        autorizador_falso["respostas"] = [envelope(LOCALIZADOS)]
        resposta = await cliente.get(
            ROTA, params={"uf": "go", "ambiente": "2"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["situacao"] == "localizados"
        assert corpo["cnpj"] == CNPJ
        assert corpo["uf_atendimento"] == "43"
        assert [item["chave"] for item in corpo["nao_encerrados"]] == [CHAVE_1, CHAVE_2]

        (enviado,) = autorizador_falso["enviados"]
        assert enviado["url"] == URL_HOMOLOGACAO
        assert (
            enviado["acao"]
            == "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeConsNaoEnc/mdfeConsNaoEnc"
        )
        assert enviado["versao"] == "1.2"
        envelope_enviado = etree.fromstring(enviado["corpo"])
        pedido = envelope_enviado.find(f".//{{{NS_MDFE}}}consMDFeNaoEnc")
        cne.validar(etree.tostring(pedido), arquivo=cne.SCHEMA_PEDIDO)
        # Sem `mdfeCabecMsg`: o MOC 3.00b §3.2.2 tornou o SOAP Header opcional e recomenda não enviar.
        assert b"mdfeCabecMsg" not in enviado["corpo"]

    async def test_nenhum_e_rejeicao_voltam_200_com_o_cstat(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso
    ):
        autorizador_falso["respostas"] = [envelope(NENHUM), envelope(REJEICAO)]
        nenhum = await cliente.get(ROTA, params={"uf": "GO"}, headers=tenant_pronto["cabecalho"])
        rejeitado = await cliente.get(ROTA, params={"uf": "GO"}, headers=tenant_pronto["cabecalho"])
        assert nenhum.json()["situacao"] == "nenhum" and nenhum.json()["nao_encerrados"] == []
        assert rejeitado.json()["situacao"] == "rejeitado"
        assert rejeitado.json()["cstat"] == "213"

    async def test_cnpj_de_outra_base_recusado_sem_chamar_o_autorizador(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso
    ):
        autorizador_falso["respostas"] = [envelope(LOCALIZADOS)]
        resposta = await cliente.get(
            ROTA, params={"uf": "GO", "cnpj": "11444777000161"}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
        assert autorizador_falso["enviados"] == []

    async def test_cnpj_da_mesma_base_e_aceito(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso
    ):
        autorizador_falso["respostas"] = [envelope(NENHUM)]
        outro_estabelecimento = CNPJ[:8] + "000262"
        resposta = await cliente.get(
            ROTA,
            params={"uf": "GO", "cnpj": outro_estabelecimento},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["cnpj"] == outro_estabelecimento

    async def test_sem_endpoint_e_501(self, cliente, tenant_pronto, autorizador_falso):
        resposta = await cliente.get(ROTA, params={"uf": "GO"}, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 501, resposta.text
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "MDFeConsNaoEnc" in resposta.json()["detail"]

    async def test_sem_certificado_e_422(self, cliente, catalogo_mdfe, autorizador_falso):
        from tests.nfe_comum import tenant_com_escopo

        dados = await tenant_com_escopo(cliente)
        resposta = await cliente.get(ROTA, params={"uf": "GO"}, headers=dados["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    @pytest.mark.parametrize(
        ("erro", "status", "codigo", "retentavel"),
        [
            (ErroTransporte("timeout"), 504, "AUTORIZADOR_INACESSIVEL", True),
            (ErroSefazDefinitivo("SOAP Fault soap:Receiver"), 502, "AUTORIZADOR_RECUSOU", False),
        ],
    )
    async def test_falha_do_autorizador(
        self,
        cliente,
        tenant_pronto,
        catalogo_mdfe,
        autorizador_falso,
        erro,
        status,
        codigo,
        retentavel,
    ):
        """Queda de transporte é 504 (retentável); SOAP Fault é recusa do autorizador, 502 e não retentável."""
        autorizador_falso["respostas"] = [envelope(NENHUM)]
        autorizador_falso["erro"] = erro
        resposta = await cliente.get(ROTA, params={"uf": "GO"}, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == status, resposta.text
        assert resposta.json()["codigo"] == codigo
        assert resposta.json()["retryable"] is retentavel

    async def test_resposta_ilegivel_e_504(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso
    ):
        # Raiz certa sem `cStat`: passa pelo envelope (registro de serviços) e o intérprete recusa.
        autorizador_falso["respostas"] = [
            envelope(
                '<retConsMDFeNaoEnc xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00"/>'
            )
        ]
        resposta = await cliente.get(ROTA, params={"uf": "GO"}, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 504, resposta.text
        assert "ilegível" in resposta.json()["detail"]

    async def test_retorno_de_outro_servico_e_504(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso
    ):
        # Raiz que não é do serviço: barrada no `desenvelopar` — resposta inesperada, nunca sucesso.
        autorizador_falso["respostas"] = [envelope("<outro/>")]
        resposta = await cliente.get(ROTA, params={"uf": "GO"}, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 504, resposta.text
        assert (
            "fora do formato do serviço mdfe.consulta_nao_encerrados" in resposta.json()["detail"]
        )

    async def test_circuito_aberto_e_504_sem_chamar(
        self, cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, monkeypatch
    ):
        from app.core.circuit import CircuitoAberto

        async def aberto(*_args, **_kwargs):
            raise CircuitoAberto(12.0)

        monkeypatch.setattr(rota, "executar", aberto)
        resposta = await cliente.get(ROTA, params={"uf": "GO"}, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 504, resposta.text
        assert "circuito aberto" in resposta.json()["detail"]
        assert autorizador_falso["enviados"] == []

    async def test_sem_credencial_e_401(self, cliente):
        resposta = await cliente.get(ROTA, params={"uf": "GO"})
        assert resposta.status_code == 401


def test_interessado_tipado_e_sem_supressao() -> None:
    """O CNPJ sai do registro tipado do certificado; nada de `object`, `getattr` ou `type: ignore` na rota."""
    import inspect
    import typing

    assert typing.get_type_hints(rota.interessado_do_certificado)["return"] is str
    fonte = inspect.getsource(rota)
    for proibido in ("type: ignore", "getattr(", ": object", "[object"):
        assert proibido not in fonte, proibido


async def test_certificado_sem_cnpj_no_titular_e_recusado(monkeypatch) -> None:
    from types import SimpleNamespace

    from app.core.catalogo_erros import CodigoErro, ErroDeCliente

    async def ativo(_sessao, _tenant_id):
        return SimpleNamespace(cnpj=None)

    monkeypatch.setattr(rota.certificados, "ativo", ativo)
    with pytest.raises(ErroDeCliente) as erro:
        await rota.interessado_do_certificado(object(), SimpleNamespace(id=1), cnpj=None)
    assert erro.value.codigo == CodigoErro.PEDIDO_INVALIDO
