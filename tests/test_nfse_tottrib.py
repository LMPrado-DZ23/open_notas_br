"""`totTrib` da DPS por regime do Simples Nacional (Anexo I v1.02, aba "RN DPS_NFS-e 1.02").

O defeito: a ME/EPP (`opSimpNac = 3`) sem percentual saía com `<indTotTrib>0</indTotTrib>`, e a regra E0712 (linha
602 da aba) diz que, para ME/EPP, "indTotTrib nunca poderá ser informado". A DPS ia à SEFIN com rejeição certa, depois
de reservar número, abrir o certificado e assinar. E pela rota a ME/EPP **sempre** saía assim: o serviço de emissão
não passava percentual nenhum ao gerador.

O que a fonte permite em `totTrib` (`TCTribTotal` de `tiposComplexos_v1.02.xsd` é um `xs:choice` obrigatório de
`vTotTrib`, `pTotTrib`, `indTotTrib` e `pTotTribSN`):

- ME/EPP: `vTotTrib`, `pTotTrib` ou `pTotTribSN`; nunca `indTotTrib` (E0712, linha 602). O `pTotTribSN` **não** é
  obrigatório: o XSD dá a escolha e a FAQ NFS-e v1.5 (assunto 20.5) o chama de facultativo para a ME/EPP;
- não optante: `vTotTrib` ou `pTotTrib`; nunca `indTotTrib` nem `pTotTribSN` (E0713, linha 603);
- MEI: nunca `pTotTribSN` (E0710, linha 605).

Correção: a ME/EPP sai com `pTotTribSN` quando `extra["p_tot_trib_sn"]` existe e, sem ele, com `pTotTrib` — o mesmo
grupo que o não optante já usa. Valor de `p_tot_trib_sn` fora do `TSDec2V2` é recusa local, antes do certificado e do
número, sem ecoar o valor.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from app.core.config import Settings, get_settings
from app.core.schemas import raiz_schemas
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import TenantFiscalConfig
from app.nfse import servico as emissao_service
from app.nfse.constants import FUSO_BR, VersaoLeiaute
from app.nfse.dps import (
    DpsInput,
    ErroRegraDps,
    Prestador,
    Tomador,
    Tributacao,
    dps_para_bytes,
)
from app.nfse.leiaute import perfil
from app.nfse.regime import Regime
from app.nfse.resiliencia import registro_padrao
from lxml import etree
from sqlalchemy import select, update

from tests.test_emissoes_ramos import (
    AdapterFalso,
    cabecalho,
    config_servico,
    configurar,
    criar_tenant,
    emitir,
    enviar_certificado,
    fatura,
    releitura_dublada,
    sessao_do_servico,
    tenant_falso,
)

CNPJ = "64339333000122"


def _entrada(
    op_simp_nac: str, *, versao: VersaoLeiaute = VersaoLeiaute.V1_01, **tributos: Any
) -> DpsInput:
    return DpsInput(
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        c_mun_emissor="5200258",
        serie=1,
        n_dps=1,
        dh_emi=datetime(2026, 11, 28, 9, 0, tzinfo=FUSO_BR),
        prestador=Prestador(
            documento=CNPJ,
            op_simp_nac=op_simp_nac,
            reg_ap_trib_sn="1" if op_simp_nac == "3" else None,
        ),
        tomador=Tomador(nome="Tomador LTDA", documento="11222333000181"),
        c_trib_nac="010701",
        x_desc_serv="Servico de teste",
        valor=Decimal("10.00"),
        tributacao=Tributacao(**tributos),
        versao_leiaute=versao,
    )


def _tot_trib(bruto: bytes) -> list[str]:
    """Nomes locais dos filhos de `totTrib` na DPS montada."""
    raiz = etree.fromstring(bruto)
    (grupo,) = raiz.iterfind(".//{*}totTrib")
    return [etree.QName(filho).localname for filho in grupo]


@pytest.fixture(params=list(VersaoLeiaute), ids=lambda v: v.value)
def versao(request) -> VersaoLeiaute:
    """A E0712 está no Anexo I do 1.01 (linha 595) e no do 1.02 (linha 602): cada caso roda nos dois leiautes."""
    return request.param


@pytest.fixture
def schema_dps(versao: VersaoLeiaute) -> etree.XMLSchema:
    regra = perfil(versao)
    return etree.XMLSchema(
        etree.parse(str(raiz_schemas() / regra.pasta_schemas / regra.xsd("DPS")))
    )


def _valida_no_xsd(schema: etree.XMLSchema, bruto: bytes) -> None:
    assert schema.validate(etree.fromstring(bruto)), list(schema.error_log)[:3]


class TestGerador:
    def test_me_epp_sem_percentual_nunca_leva_indtottrib_e0712(self, schema_dps, versao) -> None:
        bruto = dps_para_bytes(_entrada("3", versao=versao))

        assert _tot_trib(bruto) == ["pTotTrib"]
        assert b"indTotTrib" not in bruto
        _valida_no_xsd(schema_dps, bruto)

    def test_me_epp_com_percentual_do_simples_usa_ptottribsn(self, schema_dps, versao) -> None:
        bruto = dps_para_bytes(_entrada("3", versao=versao, p_tot_trib_sn=Decimal("6")))

        assert _tot_trib(bruto) == ["pTotTribSN"]
        assert b"<pTotTribSN>6.00</pTotTribSN>" in bruto
        _valida_no_xsd(schema_dps, bruto)

    def test_me_epp_com_percentuais_por_esfera_usa_ptottrib(self, schema_dps, versao) -> None:
        bruto = dps_para_bytes(_entrada("3", versao=versao, p_tot_trib_fed=Decimal("4.5")))

        assert _tot_trib(bruto) == ["pTotTrib"]
        assert b"<pTotTribFed>4.50</pTotTribFed>" in bruto
        assert b"<pTotTribEst>0.00</pTotTribEst>" in bruto
        _valida_no_xsd(schema_dps, bruto)

    def test_pTotTribSN_tem_precedencia_sobre_as_esferas(self, versao) -> None:
        bruto = dps_para_bytes(
            _entrada("3", versao=versao, p_tot_trib_sn=Decimal("6"), p_tot_trib_fed=Decimal("4.5"))
        )

        assert _tot_trib(bruto) == ["pTotTribSN"]

    @pytest.mark.parametrize("proibido", [{"p_tot_trib_sn": Decimal("6")}, {"ind_tot_trib": "0"}])
    def test_nao_optante_nunca_leva_indtottrib_nem_ptottribsn_e0713(
        self, schema_dps, versao, proibido
    ) -> None:
        with pytest.raises(ErroRegraDps, match="E0713"):
            dps_para_bytes(_entrada("1", versao=versao, **proibido))

        bruto = dps_para_bytes(_entrada("1", versao=versao))
        assert _tot_trib(bruto) == ["pTotTrib"]
        _valida_no_xsd(schema_dps, bruto)

    def test_mei_continua_com_indtottrib_e_nunca_ptottribsn_e0710(self, schema_dps, versao) -> None:
        with pytest.raises(ErroRegraDps, match="E0710"):
            dps_para_bytes(_entrada("2", versao=versao, p_tot_trib_sn=Decimal("6")))

        bruto = dps_para_bytes(_entrada("2", versao=versao))
        assert _tot_trib(bruto) == ["indTotTrib"]
        _valida_no_xsd(schema_dps, bruto)


@pytest.fixture
def servico_dublado(monkeypatch):
    """Certificado e assinatura dublados; a montagem da DPS é a real."""
    from app.webhooks import service as webhook_service

    async def ativo(_sessao, _tenant_id):
        return SimpleNamespace(id=uuid.uuid4())

    async def abrir(_sessao, registro, **_k: Any):
        return SimpleNamespace(cnpj="11222333000181")

    async def sem_webhook(*_a: Any, **_k: Any):
        return None

    monkeypatch.setattr(emissao_service.certificados, "ativo", ativo)
    monkeypatch.setattr(emissao_service.certificados, "abrir_para_uso", abrir)
    monkeypatch.setattr(emissao_service, "assinar_dps", lambda xml, cert: xml)
    monkeypatch.setattr(webhook_service, "enfileirar", sem_webhook)
    releitura_dublada(monkeypatch)
    return monkeypatch


def _config_me_epp(**extra: Any) -> SimpleNamespace:
    return config_servico(simples_nacional=True, extra=extra)


class TestServico:
    @pytest.mark.parametrize(
        "valor",
        [
            "abc",
            "100",
            "-1",
            "-0",
            "NaN",
            "Infinity",
            "1E+30",
            "1.234",
            "99.995",
            "6.005",
            "99.999",
        ],
    )
    async def test_percentual_fora_do_xsd_recusa_antes_do_certificado_e_do_numero(
        self, servico_dublado, valor: str
    ) -> None:
        aberturas: list[str] = []

        async def ativo(_sessao: Any, _tenant_id: Any) -> Any:
            aberturas.append("certificado")
            raise AssertionError("o certificado não pode ser lido com pTotTribSN fora do XSD")

        async def abrir(*_a: Any, **_k: Any) -> Any:
            aberturas.append("abertura")
            raise AssertionError("o certificado não pode ser aberto com pTotTribSN fora do XSD")

        servico_dublado.setattr(emissao_service.certificados, "ativo", ativo)
        servico_dublado.setattr(emissao_service.certificados, "abrir_para_uso", abrir)
        invoice = fatura()
        sessao = sessao_do_servico(_config_me_epp(p_tot_trib_sn=valor))
        adapter = AdapterFalso()

        with pytest.raises(emissao_service.RegraDpsRecusada) as erro:
            await emissao_service.emitir(
                sessao, tenant_falso(invoice.tenant_id), invoice, adapter=adapter
            )

        assert erro.value.campo == "p_tot_trib_sn"
        assert erro.value.regra == "TSDec2V2"
        assert valor not in str(erro.value).replace("p_tot_trib_sn", "")
        assert isinstance(erro.value, emissao_service.ErroDeEmissao)
        assert not aberturas, "nada de certificado"
        assert not adapter.emitidos, "nada transmitido"
        assert len(sessao.executadas) == 2, (
            "só documento e configuração: o número não foi reservado"
        )
        assert invoice.status is StatusFatura.PENDENTE

    @pytest.mark.parametrize(
        ("valor", "no_xml"),
        [
            ("0", "0.00"),
            ("0.000", "0.00"),
            ("6", "6.00"),
            ("6.5", "6.50"),
            ("6.500", "6.50"),
            ("99.99", "99.99"),
            ("99.990", "99.99"),
        ],
    )
    def test_limites_do_tipo_passam_e_saem_validos(
        self, valor: str, no_xml: str, schema_dps, versao
    ) -> None:
        percentual = emissao_service._p_tot_trib_sn(_config_me_epp(p_tot_trib_sn=valor))
        bruto = dps_para_bytes(_entrada("3", versao=versao, p_tot_trib_sn=percentual))

        assert f"<pTotTribSN>{no_xml}</pTotTribSN>".encode() in bruto
        _valida_no_xsd(schema_dps, bruto)

    def test_99_995_arredondado_sairia_do_tipo(self, schema_dps, versao) -> None:
        """Por que a terceira casa é recusada: menor que 100, 99,995 sairia "100.00", que o XSD não aceita."""
        bruto = dps_para_bytes(_entrada("3", versao=versao, p_tot_trib_sn=Decimal("99.995")))

        assert b"<pTotTribSN>100.00</pTotTribSN>" in bruto
        assert not schema_dps.validate(etree.fromstring(bruto))

    @pytest.mark.parametrize(
        ("mei", "simples"), [(False, False), (True, True)], ids=["nao-optante", "mei"]
    )
    def test_outros_regimes_ignoram_o_percentual(self, mei: bool, simples: bool) -> None:
        dia = date(2026, 12, 12)
        emissao_service._conferir_configuracao(
            config_servico(extra={"p_tot_trib_sn": "abc"}), Regime(simples, mei), dia, dia
        )

    @pytest.mark.parametrize(
        ("extra", "grupo"),
        [
            ({}, "pTotTrib"),
            ({"p_tot_trib_sn": "6.00"}, "pTotTribSN"),
            ({"p_tot_trib_sn": ""}, "pTotTrib"),
        ],
        ids=["sem-percentual", "com-percentual", "percentual-vazio"],
    )
    async def test_me_epp_emite_sem_indtottrib(
        self, servico_dublado, extra: dict[str, str], grupo: str
    ) -> None:
        enviados: list[bytes] = []
        servico_dublado.setattr(
            emissao_service, "assinar_dps", lambda xml, cert: enviados.append(xml) or xml
        )
        invoice = fatura()

        documento = await emissao_service.emitir(
            sessao_do_servico(_config_me_epp(**extra)),
            tenant_falso(invoice.tenant_id),
            invoice,
            adapter=AdapterFalso(),
        )

        assert documento.chave
        assert _tot_trib(enviados[0]) == [grupo]
        assert b"indTotTrib" not in enviados[0]


@pytest.fixture(autouse=True)
def circuito_zerado():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def pronto_me_epp(cliente, app_teste):
    """Tenant ME/EPP (o padrão do cadastro: `simples_nacional=True`) com certificado e dublê da SEFIN."""
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    tenant = await criar_tenant(cliente, "tottrib-me-epp")
    await configurar(cliente, tenant, simples_nacional=True)
    await enviar_certificado(cliente, tenant)
    yield {"tenant": tenant, "cabecalho": cabecalho(tenant)}
    app_teste.dependency_overrides.clear()


class TestHttp:
    async def test_me_epp_padrao_do_cadastro_emite_sem_indtottrib(
        self, cliente, pronto_me_epp, sessao_db
    ) -> None:
        resposta = await emitir(cliente, pronto_me_epp["tenant"], "tottrib-sem")

        assert resposta.status_code == 201, resposta.text
        documento = (await sessao_db.execute(select(FiscalDocument))).scalar_one()
        assert "indTotTrib" not in documento.xml_assinado
        assert "<pTotTribFed>0.00</pTotTribFed>" in documento.xml_assinado

    async def test_me_epp_com_percentual_emite_ptottribsn(
        self, cliente, pronto_me_epp, sessao_db
    ) -> None:
        await sessao_db.execute(update(TenantFiscalConfig).values(extra={"p_tot_trib_sn": "6.00"}))
        await sessao_db.commit()

        resposta = await emitir(cliente, pronto_me_epp["tenant"], "tottrib-com")

        assert resposta.status_code == 201, resposta.text
        documento = (await sessao_db.execute(select(FiscalDocument))).scalar_one()
        assert "<pTotTribSN>6.00</pTotTribSN>" in documento.xml_assinado
        assert "indTotTrib" not in documento.xml_assinado

    async def test_percentual_fora_do_xsd_422_sem_gastar_numero(
        self, cliente, pronto_me_epp, sessao_db
    ) -> None:
        await sessao_db.execute(update(TenantFiscalConfig).values(extra={"p_tot_trib_sn": "150"}))
        await sessao_db.commit()
        antes = (
            await sessao_db.execute(select(TenantFiscalConfig.proximo_numero_dps))
        ).scalar_one()

        resposta = await emitir(cliente, pronto_me_epp["tenant"], "tottrib-invalido")

        assert resposta.status_code == 422, resposta.text
        assert "p_tot_trib_sn" in resposta.text
        assert "150" not in resposta.text
        sessao_db.expire_all()
        depois = (
            await sessao_db.execute(select(TenantFiscalConfig.proximo_numero_dps))
        ).scalar_one()
        assert depois == antes, "a recusa local não consome número de DPS"
        assert (await sessao_db.execute(select(FiscalDocument))).first() is None
        fatura_gravada = (await sessao_db.execute(select(Invoice))).scalar_one()
        assert fatura_gravada.status is StatusFatura.PENDENTE

    @pytest.mark.parametrize(
        ("regime", "esperado"),
        [
            ({"simples_nacional": False}, "<pTotTrib>"),
            ({"simples_nacional": True, "optante_mei": True}, "<indTotTrib>0</indTotTrib>"),
        ],
        ids=["nao-optante", "mei"],
    )
    async def test_nao_optante_e_mei_seguem_emitindo(
        self, cliente, app_teste, sessao_db, regime: dict[str, bool], esperado: str
    ) -> None:
        app_teste.dependency_overrides[get_settings] = lambda: Settings(
            environment="test", nfse_adapter="mock"
        )
        tenant = await criar_tenant(cliente, f"tottrib-{len(regime)}")
        await configurar(cliente, tenant, **regime)
        await enviar_certificado(cliente, tenant)
        try:
            resposta = await emitir(cliente, tenant, "tottrib-regime")
        finally:
            app_teste.dependency_overrides.clear()

        assert resposta.status_code == 201, resposta.text
        documento = (await sessao_db.execute(select(FiscalDocument))).scalar_one()
        assert esperado in documento.xml_assinado
        assert "pTotTribSN" not in documento.xml_assinado
