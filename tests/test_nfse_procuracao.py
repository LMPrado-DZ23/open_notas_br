"""Procuração: os estados que permitem e os que barram, com a data de emissão no centro.

A regra que este arquivo prende: **certificado válido não é autorização para emitir em nome de outro CNPJ**. A
procuração é o que autoriza — e ela tem vigência, começo e revogação.

Cada teste aqui corresponde a uma forma de alguém tentar emitir sem poder: sem procuração, com procuração vencida,
com procuração que ainda não começou, com procuração revogada, e com procuração **sem prazo** (que parece uma
procuração eterna e não é prova de nada).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.db.models.procuracao import Procuracao
from app.nfse.procuracao import PERMITIDAS, ResultadoProcuracao, SituacaoProcuracao, avaliar

OUTORGANTE = "11222333000181"
PROCURADOR = "44555666000177"
EMISSAO = date(2026, 12, 10)


def procuracao(
    *,
    outorgante: str = OUTORGANTE,
    procurador: str = PROCURADOR,
    valida_de: date | None = None,
    valida_ate: date | None = date(2027, 12, 31),
    revogada_em: datetime | None = None,
    tipo: str = "nfse_nacional",
) -> Procuracao:
    return Procuracao(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        outorgante_cnpj=outorgante,
        procurador_cnpj=procurador,
        tipo=tipo,
        valida_de=valida_de,
        valida_ate=valida_ate,
        revogada_em=revogada_em,
        fonte_id="F-NFSE-GUIA-PROCURACAO-1.4",
    )


class TestTitular:
    def test_certificado_do_proprio_emitente(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE, procurador=OUTORGANTE, procuracoes=(), data_emissao=EMISSAO
        )
        assert resultado.situacao is SituacaoProcuracao.TITULAR
        assert resultado.permite is True
        assert "não há representação" in resultado.motivo

    def test_titular_ignora_procuracao_registrada(self) -> None:
        """Ter procuração não muda o caso normal: quem assina é o próprio emitente."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=OUTORGANTE,
            procuracoes=(procuracao(),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.TITULAR

    def test_cnpj_formatado_e_normalizado(self) -> None:
        resultado = avaliar(
            outorgante="11.222.333/0001-81",
            procurador="11222333000181",
            procuracoes=(),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.TITULAR


class TestVigente:
    def test_dentro_da_vigencia_permite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_ate=date(2027, 12, 31)),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.VIGENTE
        assert resultado.permite is True
        assert resultado.procuracao_id is not None
        assert "2027-12-31" in resultado.motivo

    def test_ultimo_dia_ainda_permite(self) -> None:
        """`valida_ate` é inclusivo: no dia do vencimento ainda vale."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_ate=EMISSAO),),
            data_emissao=EMISSAO,
        )
        assert resultado.permite is True

    def test_primeiro_dia_permite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_de=EMISSAO),),
            data_emissao=EMISSAO,
        )
        assert resultado.permite is True

    def test_renovacao_usa_a_mais_recente(self) -> None:
        antiga = procuracao(valida_ate=date(2026, 6, 30))
        nova = procuracao(valida_de=date(2026, 7, 1), valida_ate=date(2027, 12, 31))
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(nova, antiga),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.VIGENTE
        assert "2027-12-31" in resultado.motivo

    def test_exigir_permite_nao_levanta(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(),),
            data_emissao=EMISSAO,
        )
        resultado.exigir_permite()

    def test_permitidas_e_o_conjunto_de_sucesso(self) -> None:
        assert {SituacaoProcuracao.TITULAR, SituacaoProcuracao.VIGENTE} == PERMITIDAS


class TestAusente:
    def test_sem_procuracao_nao_emite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE, procurador=PROCURADOR, procuracoes=(), data_emissao=EMISSAO
        )
        assert resultado.situacao is SituacaoProcuracao.AUSENTE
        assert resultado.permite is False
        assert "Portal de Serviços" in resultado.motivo

    def test_procuracao_de_outro_par_nao_serve(self) -> None:
        """Procuração existe, mas é de outro outorgante: não vale como se fosse desta."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(outorgante="99988877000166"),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.AUSENTE

    def test_procuracao_de_outro_procurador_nao_serve(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(procurador="99988877000166"),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.AUSENTE

    def test_exigir_permite_levanta(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE, procurador=PROCURADOR, procuracoes=(), data_emissao=EMISSAO
        )
        with pytest.raises(ValueError, match="não há procuração"):
            resultado.exigir_permite()


class TestVencida:
    def test_depois_da_data_nao_emite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_ate=date(2026, 11, 30)),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.VENCIDA
        assert resultado.permite is False
        assert "venceu em 2026-11-30" in resultado.motivo

    def test_sem_data_de_termino_e_vencida(self) -> None:
        """Procuração sem prazo parece eterna; tratar como vencida é o único jeito de não inventar vigência."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_ate=None),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.VENCIDA
        assert resultado.permite is False
        assert "sem prazo" in resultado.motivo

    def test_data_de_emissao_manda_nao_a_de_hoje(self) -> None:
        """Emitir com data retroativa exige conferir a vigência naquela data, não em hoje."""
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_de=date(2026, 6, 1), valida_ate=date(2026, 8, 31)),),
            data_emissao=date(2026, 7, 15),
        )
        assert resultado.situacao is SituacaoProcuracao.VIGENTE


class TestAindaNaoVigente:
    def test_antes_do_inicio_nao_emite(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(valida_de=date(2027, 1, 1)),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.AINDA_NAO_VIGENTE
        assert resultado.permite is False
        assert "2027-01-01" in resultado.motivo


class TestRevogada:
    def test_revogada_nao_emite_mesmo_dentro_da_vigencia(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(revogada_em=datetime(2026, 11, 1, tzinfo=UTC)),),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.REVOGADA
        assert resultado.permite is False
        assert "revogada em 2026-11-01" in resultado.motivo

    def test_revogada_vence_a_renovacao_mais_recente(self) -> None:
        """Revogação da mais recente não pode ser contornada por uma anterior ainda válida."""
        antiga = procuracao(valida_ate=date(2026, 12, 31))
        recente = procuracao(
            valida_de=date(2026, 11, 1),
            valida_ate=date(2027, 12, 31),
            revogada_em=datetime(2026, 11, 20, tzinfo=UTC),
        )
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(antiga, recente),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.REVOGADA


class TestResultado:
    def test_campos_do_resultado(self) -> None:
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(procuracao(),),
            data_emissao=EMISSAO,
        )
        assert isinstance(resultado, ResultadoProcuracao)
        assert resultado.outorgante == OUTORGANTE
        assert resultado.procurador == PROCURADOR


class TestPersistencia:
    """O modelo da migration 0024 grava, consulta, revoga e isola por tenant."""

    async def _tenant(self, sessao_db):
        """Tenant criado direto na sessão: estes testes são de modelo, não de HTTP."""
        from app.db.models.tenant import Tenant

        tenant = Tenant(
            slug=f"proc-modelo-{uuid.uuid4().hex[:8]}",
            nome="Modelo LTDA",
            # Colunas NOT NULL da tabela: sem elas o INSERT nem chega ao que este teste quer provar.
            api_key_prefix="proc",
            api_key_hash="hash-de-teste",
        )
        sessao_db.add(tenant)
        await sessao_db.commit()
        return tenant

    async def test_grava_e_le(self, sessao_db) -> None:
        from sqlalchemy import select

        tenant = await self._tenant(sessao_db)
        registro = procuracao()
        registro.tenant_id = tenant.id
        sessao_db.add(registro)
        await sessao_db.commit()

        lido = await sessao_db.scalar(select(Procuracao).where(Procuracao.tenant_id == tenant.id))
        assert lido is not None
        assert lido.outorgante_cnpj == OUTORGANTE
        assert lido.fonte_id == "F-NFSE-GUIA-PROCURACAO-1.4"
        assert lido.tipo == "nfse_nacional"
        assert lido.created_at is not None

        # E a decisão usa o registro que veio do banco.
        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(lido,),
            data_emissao=EMISSAO,
        )
        assert resultado.permite is True

    async def test_revogacao_impede(self, sessao_db, tenant_pronto) -> None:
        from app.db.models.tenant import Tenant
        from sqlalchemy import select

        tenant = await sessao_db.scalar(
            select(Tenant).where(Tenant.slug == tenant_pronto["tenant"]["slug"])
        )
        assert tenant is not None
        registro = procuracao()
        registro.tenant_id = tenant.id
        sessao_db.add(registro)
        await sessao_db.commit()

        registro.revogada_em = datetime(2026, 12, 1, tzinfo=UTC)
        await sessao_db.commit()
        await sessao_db.refresh(registro)

        resultado = avaliar(
            outorgante=OUTORGANTE,
            procurador=PROCURADOR,
            procuracoes=(registro,),
            data_emissao=EMISSAO,
        )
        assert resultado.situacao is SituacaoProcuracao.REVOGADA


class TestEmissaoComProcuracao:
    """A procuracao deixa de ser regra solta e vira portao no caminho de emissao da NFS-e.

    Cenario: o prestador configurado (`cnpj_prestador`) e diferente do titular do certificado. Sem procuracao
    vigente, a emissao para ANTES de assinar; com procuracao vigente, segue e assina.
    """

    #: Diferente do CNPJ do certificado de teste (11222333000181) — senão prestador e titular seriam o mesmo e
    #: não haveria representação nenhuma a autorizar.
    OUTRO = "99888777000166"

    async def _preparado(self, cliente, app_teste, sessao_db, *, cnpj_prestador: str):
        from app.core.config import Settings, get_settings
        from app.db.models.tenant import Tenant
        from sqlalchemy import select

        from tests.test_fase2_certificado import SENHA, gerar_pfx

        # Slug único por teste: reaproveitar slug faz o segundo POST falhar e a fixture seguir com chave inválida.
        slug = f"proc-{uuid.uuid4().hex[:10]}"
        resposta = await cliente.post("/v1/tenants", json={"slug": slug, "nome": "Procuração LTDA"})
        assert resposta.status_code in (200, 201), resposta.text
        dados = resposta.json()
        cabecalho = {"X-API-Key": dados["api_key"]}
        app_teste.dependency_overrides[get_settings] = lambda: Settings(
            environment="test", nfse_adapter="mock"
        )
        config = await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "simples_nacional": True,
                "regime_tributario": 1,
                "municipio_ibge": "3550308",
                "regime_inicio": "2020-01-01",
                "uf": "SP",
                "ambiente": "homologacao",
                "codigo_tributacao_nacional": "010701",
                "serie_dps": "1",
                "aliquota_iss": 0.05,
                "cnpj_prestador": cnpj_prestador,
            },
            headers=cabecalho,
        )
        assert config.status_code == 200, config.text
        certificado = await cliente.post(
            "/v1/me/certificados",
            files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
            data={"senha": SENHA.decode(), "apelido": "a1"},
            headers=cabecalho,
        )
        assert certificado.status_code in (200, 201), certificado.text
        tenant = (await sessao_db.execute(select(Tenant).where(Tenant.slug == slug))).scalar_one()
        return tenant, dados

    async def test_sem_procuracao_nao_assina(self, cliente, app_teste, sessao_db) -> None:
        from app.db.models.enums import StatusFatura
        from app.db.models.invoice import Invoice
        from app.nfse import servico
        from app.nfse.adapter import SefinMockAdapter

        tenant, _ = await self._preparado(cliente, app_teste, sessao_db, cnpj_prestador=self.OUTRO)
        fatura = Invoice(
            tenant_id=tenant.id,
            idempotency_key="proc-sem",
            status=StatusFatura.PENDENTE,
            valor_servico="50.00",
            descricao_servico="Servico",
            competencia="2026-11",
            payload={"data_competencia": "2026-11-28"},
        )
        sessao_db.add(fatura)
        await sessao_db.flush()

        with pytest.raises(servico.RepresentacaoNaoAutorizada) as erro:
            await servico.emitir(sessao_db, tenant, fatura, adapter=SefinMockAdapter())

        assert erro.value.situacao == SituacaoProcuracao.AUSENTE.value
        assert "não há procuração" in str(erro.value)
        # Nada foi autorizado: a fatura não pode ter virado AUTORIZADA.
        assert fatura.status is not StatusFatura.AUTORIZADA

        from app.core.config import get_settings as _get_settings

        app_teste.dependency_overrides.pop(_get_settings, None)

    async def test_com_procuracao_vigente_assina(self, cliente, app_teste, sessao_db) -> None:
        from app.db.models.enums import StatusFatura
        from app.db.models.invoice import Invoice
        from app.nfse import servico
        from app.nfse.adapter import SefinMockAdapter

        tenant, _ = await self._preparado(cliente, app_teste, sessao_db, cnpj_prestador=self.OUTRO)

        from app.db.models.tenant import TenantCertificate
        from sqlalchemy import select

        certificado = await sessao_db.scalar(
            select(TenantCertificate).where(TenantCertificate.tenant_id == tenant.id)
        )
        assert certificado is not None and certificado.cnpj is not None
        # A emissão real usa a data de hoje (`created_at` da fatura), então a validade é relativa ao relógio: uma
        # data fixa faria o teste vencer sozinho no dia seguinte a ela.
        registro = procuracao(
            outorgante=self.OUTRO,
            procurador=certificado.cnpj,
            valida_ate=date.today() + timedelta(days=365),
        )
        registro.tenant_id = tenant.id
        sessao_db.add(registro)
        await sessao_db.commit()

        fatura = Invoice(
            tenant_id=tenant.id,
            idempotency_key="proc-com",
            status=StatusFatura.PENDENTE,
            valor_servico="50.00",
            descricao_servico="Servico",
            competencia="2026-11",
            payload={"data_competencia": "2026-11-28"},
        )
        sessao_db.add(fatura)
        await sessao_db.flush()

        documento = await servico.emitir(sessao_db, tenant, fatura, adapter=SefinMockAdapter())
        assert documento.chave is not None
        assert fatura.status is StatusFatura.AUTORIZADA

        from app.core.config import get_settings as _get_settings

        app_teste.dependency_overrides.pop(_get_settings, None)

    async def test_rota_devolve_409_com_codigo(self, cliente, app_teste, sessao_db) -> None:
        """Na API, representação bloqueada é 409 com código estável — não 422 genérico."""
        from app.db.models.enums import StatusFatura
        from app.db.models.invoice import Invoice

        tenant, dados = await self._preparado(
            cliente, app_teste, sessao_db, cnpj_prestador=self.OUTRO
        )
        fatura = Invoice(
            tenant_id=tenant.id,
            idempotency_key="proc-rota",
            status=StatusFatura.PENDENTE,
            valor_servico="50.00",
            descricao_servico="Servico",
            competencia="2026-11",
            payload={"data_competencia": "2026-11-28"},
        )
        sessao_db.add(fatura)
        await sessao_db.commit()

        resposta = await cliente.post(
            "/v1/emissoes",
            json={
                "idempotency_key": "proc-rota-http",
                "valor": "50.00",
                "descricao": "Servico",
                "competencia": "2026-11",
                "data_competencia": "2026-11-28",
            },
            headers={"X-API-Key": dados["api_key"]},
        )

        assert resposta.status_code == 409, resposta.text
        corpo = resposta.json()
        # O handler de erro da aplicação achata `detail` em texto; por isso a situação vai DENTRO da mensagem e o
        # código estável viaja no cabeçalho — um dict em `detail` se perderia silenciosamente.
        assert resposta.headers["X-Codigo-Erro"] == "REPRESENTACAO_BLOQUEADA"
        assert "representação bloqueada" in corpo["detail"]
        assert SituacaoProcuracao.AUSENTE.value in corpo["detail"]

        from app.core.config import get_settings as _gs

        app_teste.dependency_overrides.pop(_gs, None)


class TestCnpjPrestadorNaConfig:
    """A config recusa CNPJ de prestador inválido e normaliza o formatado.

    Sem isso, `cnpj_prestador` com 13 dígitos entraria no banco e a divergência com o certificado nunca seria
    detectada — a nota sairia em nome de um CNPJ que não existe.
    """

    def test_aceita_formatado_e_normaliza(self) -> None:
        from app.tenants.schemas import TenantFiscalConfigIn

        dados = TenantFiscalConfigIn(
            simples_nacional=True,
            regime_tributario=1,
            municipio_ibge="3550308",
            cnpj_prestador="11.222.333/0001-66",
        )
        assert dados.cnpj_prestador == "11222333000166"

    def test_recusa_curto(self) -> None:
        """Curto demais cai no próprio campo (min_length), antes do validador."""
        from app.tenants.schemas import TenantFiscalConfigIn
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            TenantFiscalConfigIn(
                simples_nacional=True,
                regime_tributario=1,
                municipio_ibge="3550308",
                cnpj_prestador="1122233300016",
            )

    def test_recusa_sem_14_digitos(self) -> None:
        """Comprido o bastante, mas fora da forma do CNPJ (DV com letra): é o validador que barra."""
        from app.tenants.schemas import TenantFiscalConfigIn
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="CNPJ deve ter 14 posições"):
            TenantFiscalConfigIn(
                simples_nacional=True,
                regime_tributario=1,
                municipio_ibge="3550308",
                cnpj_prestador="abcdefghijklmn",
            )

    def test_aceita_alfanumerico_na_forma_canonica(self) -> None:
        """CNPJ alfanumérico (NT 2025.001): letras nas 12 primeiras posições; minúscula e máscara normalizadas."""
        from app.tenants.schemas import TenantFiscalConfigIn

        dados = TenantFiscalConfigIn(
            simples_nacional=True,
            regime_tributario=1,
            municipio_ibge="3550308",
            cnpj_prestador="12.abc.345/01de-35",
        )
        assert dados.cnpj_prestador == "12ABC34501DE35"

    def test_ausente_e_permitido(self) -> None:
        from app.tenants.schemas import TenantFiscalConfigIn

        assert (
            TenantFiscalConfigIn(
                simples_nacional=True, regime_tributario=1, municipio_ibge="3550308"
            ).cnpj_prestador
            is None
        )
