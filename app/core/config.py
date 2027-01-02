"""Configuração da aplicação, carregada de variáveis de ambiente.

Regra dura: **nenhum segredo tem valor padrão utilizável**. A chave-mestra do
cofre de certificados e o token administrativo vêm do ambiente. Em
desenvolvimento, a ausência da chave-mestra gera uma chave efêmera em memória com
aviso explícito no log; em produção a aplicação se recusa a subir.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import logging
from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

Ambiente = Literal["development", "staging", "production", "test"]

#: Chave efêmera de desenvolvimento, criada uma vez por processo.


def decodificar_chave_mestra(valor: str, *, nome: str) -> bytes:
    """Decodifica base64 de exatamente 32 bytes, com mensagem de erro útil e sem o valor."""
    bruto = (valor or "").strip()
    if not bruto:
        raise ValueError(f"{nome} ausente")
    try:
        chave = base64.b64decode(bruto, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"{nome} não é base64 válido") from exc
    if len(chave) != 32:
        raise ValueError(f"{nome} precisa ter 32 bytes (tem {len(chave)})")
    return chave


class Settings(BaseSettings):
    """Configuração tipada da aplicação."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # -- aplicação ----------------------------------------------------
    environment: Ambiente = "development"
    #: Retornos fiscais sintéticos ficam bloqueados fora de teste por padrão.
    simulacao_fiscal_habilitada: bool = False
    #: Integra Contador (ADR 0042): transmissão de declaração em produção, desligada por padrão. Só se liga com a
    #: autorização escrita do dono para o CNPJ (D38); leitura e guia não dependem desta chave.
    integra_contador_transmissao_habilitada: bool = False
    log_level: str = "INFO"
    log_json: bool = True
    # `0.0.0.0` é intencional: a API roda em container e a exposição é decidida pelo Compose/rede.
    # Não é serviço de internet direto — daí o `nosec` com motivo, em vez de escutar só em loopback e
    # quebrar o `docker compose`.
    api_host: str = "0.0.0.0"  # nosec B104
    api_port: int = 8080
    api_page_size_default: int = 50
    api_page_size_max: int = 200
    #: Origens permitidas para CORS, separadas por vírgula. Vazio = nenhuma
    #: origem de navegador liberada (integração servidor-a-servidor não precisa).
    cors_origins: str = ""

    # -- banco --------------------------------------------------------
    database_url: str = "postgresql+asyncpg://notasbr:notasbr@127.0.0.1:55434/notasbr"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    #: Conexões a mais, por processo, só da trilha à parte (`app/db/trilha.py`). O processo usa no máximo
    #: `db_pool_size + db_max_overflow + db_trilha_pool_size` mais as 2 dos avisos de serviço, e o `max_connections` do banco tem de comportar a soma.
    db_trilha_pool_size: int = Field(default=5, ge=1)
    db_echo: bool = False
    #: Teto por consulta no servidor (`statement_timeout`). Sem ele, uma consulta patológica
    #: segura a conexão para sempre e esgota o pool — a API inteira para por causa de uma query.
    #: 60 s é folgado para o caminho síncrono; lote e apuração longa devem rodar no worker com
    #: valor próprio, não aumentar este.
    db_statement_timeout_ms: int = 60_000
    #: Transação ociosa é desperdício de conexão: depois disto o Postgres derruba a sessão em vez
    #: de deixá-la presa (falha de aplicação vira erro claro, não silêncio).
    db_idle_tx_timeout_ms: int = 120_000
    #: Teto do **worker**. Um lote de emissões dura minutos; herdar o teto da API (60 s) abortaria o
    #: lote no meio, deixando documentos processados pela metade.
    db_statement_timeout_worker_ms: int = 600_000
    #: Recicla conexões depois deste tempo. `pool_pre_ping` cobre queda silenciosa, mas reciclar
    #: evita carregar conexão velha por horas atrás de firewall/PgBouncer.
    db_pool_recycle_s: int = 1_800

    # -- rastreamento (ADR 0003) --------------------------------------
    #: URL completa do coletor OTLP/HTTP (`http://coletor:4318/v1/traces`). Vazia desliga o rastreamento.
    rastreamento_otlp_url: str = ""
    #: Fração das requisições e dos jobs que viram trace (0 a 1).
    rastreamento_amostragem: float = Field(default=1.0, ge=0, le=1)

    # -- redis --------------------------------------------------------
    redis_url: str = "redis://127.0.0.1:56379/0"

    # -- segredos -----------------------------------------------------
    master_encryption_key: str = ""
    #: Chaves-mestras que já valeram, da mais antiga à mais recente, separadas por vírgula. Só conferem elos antigos da
    #: trilha de auditoria (`auditoria_cadeia.verificar`): não abrem cofre e não assinam nada.
    master_encryption_keys_anteriores: str = ""
    admin_api_token: str = ""
    #: Credencial de `/metrics` (`Authorization: Bearer`). Vazia: a rota só existe em development e test.
    metricas_token: str = ""
    # -- identidade (token OIDC/JWT dos sistemas DZ23) -----------------
    #: Emissor esperado (`iss`). Vazio desliga a autenticação por token.
    oidc_issuer: str = ""
    #: Audiência esperada (`aud`): o identificador deste motor no provedor.
    oidc_audience: str = ""
    #: Chave pública PEM (estática) OU URL de JWKS. Exatamente uma precisa existir para validar.
    oidc_chave_publica: str = ""
    oidc_jwks_url: str = ""
    #: Tolerância de relógio, em segundos. Pequena de propósito.
    oidc_tolerancia_s: int = 30
    #: Claim que carrega o tenant. Provedores divergem; o padrão é `tenant`.
    oidc_claim_tenant: str = "tenant"
    #: Valores de `acr` que o provedor usa para MFA, separados por vírgula. Vazio: só `amr` prova MFA.
    oidc_acr_mfa: str = ""
    #: Desenvolvimento: libera `/v1/tenants` sem token. **Padrão fechado** — precisa ser escrito no ambiente,
    #: e cada uso avisa no log. Em produção, deixar ligado é criar empresa por qualquer um.
    admin_bootstrap_aberto: bool = False

    # -- NFS-e Nacional (Fase 3) --------------------------------------
    # [A VALIDAR] URL base não confirmada em fonte oficial. Vem do ambiente.
    sefin_base_url: str = ""
    sefin_homologacao_base_url: str = ""
    sefin_producao_base_url: str = ""
    sefin_timeout_seconds: int = 30
    #: Permite apontar a SEFIN para host que não seja `nfse.gov.br`.
    #: Só para espelho interno/homologação própria; desligado por padrão.
    sefin_permitir_host_nao_oficial: bool = False
    #: Hosts/IPs HTTPS exatos autorizados para espelho de homologação, separados por vírgula.
    sefin_hosts_override_allowlist: str = ""
    #: Leiaute da NFS-e nacional em **produção** a partir de 08/12/2026, 20h (ADR 0017): `1.02` (padrão, endpoints v2)
    #: ou `1.01` (endpoints antigos, só enquanto o portal os mantiver — data de desligamento não publicada). A
    #: Produção Restrita trabalha sempre no 1.02 e não é afetada por esta chave.
    nfse_versao_leiaute_producao: Literal["1.01", "1.02"] = "1.02"
    #: Base HTTPS da API do DANFSe no ADN, por ambiente. **Vazia por padrão, e sem ela nada é chamado**: o manual do
    #: ADN v2.1 (seção 1.5.2) dá só a rota relativa `/danfse/{chaveAcesso}` e nenhuma fonte versionada dá a base
    #: (`app.nfse.adapter.PENDENCIA_ROTA_DANFSE`). Só o operador que tem a documentação oficial a preenche.
    nfse_danfse_base_url_homologacao: str = ""
    nfse_danfse_base_url_producao: str = ""
    #: `sefin` = cliente real (padrão). `mock` = dublê determinístico, para
    #: demonstrar o fluxo sem certificado real e rodar a suíte em CI.
    # -- Frete / etiqueta de envio (Melhor Envio) -----------------------
    # Credenciais do APLICATIVO (uma por plataforma, não por lojista). O token de
    # cada lojista é obtido por OAuth e guardado cifrado por tenant; nunca aqui.
    melhor_envio_client_id: str = ""
    melhor_envio_client_secret: str = ""
    melhor_envio_redirect_uri: str = ""
    # Sandbox por padrão: etiqueta em produção custa dinheiro de verdade.
    melhor_envio_sandbox: bool = True

    nfse_adapter: str = "sefin"

    #: Liga o rate limit por tenant. Padrão **falso** de propósito: ligar de uma vez
    #: mudaria o comportamento de todas as rotas existentes. Quem quer, liga.
    #: Operações de plataforma (replay de DLQ). Desligadas por padrão: sem chave
    #: configurada a rota responde 404, não 403. Ver docs/adr/0001-admin-auth.md.
    admin_habilitado: bool = False
    admin_api_key: str | None = None
    #: Janela da evidência de MFA (`amr`/`acr` + `auth_time` do token) exigida do `SUPER_ADMIN` em toda rota de
    #: plataforma (ADR-014, `docs/DECISOES.md`: MFA obrigatório para operação humana crítica). Em minutos.
    admin_mfa_janela_minutos: int = Field(default=15, ge=1, le=1440)

    #: Chave de serviço (`nbs_`, `app/servicos`): endereços e redes de onde ela é aceita, separados por vírgula. Vazio = qualquer.
    #: É o endereço de quem conecta; atrás de proxy, só vale com o encaminhamento do endereço configurado no servidor HTTP.
    admin_servico_origens: str = ""
    #: Pedidos por minuto de cada chave de serviço válida.
    admin_servico_por_minuto: int = Field(default=120, ge=1)
    #: Recusas de credencial por minuto e por endereço, antes de responder 429. Não barra a chave válida.
    admin_servico_recusas_por_minuto: int = Field(default=10, ge=1)
    #: Recusas de credencial por minuto que entram na trilha, somados todos os endereços: um teto para as desconhecidas, outro para cada chave
    #: reconhecida. O que passa fica no log e na métrica.
    admin_servico_recusas_na_trilha_por_minuto: int = Field(default=60, ge=1)

    #: Diretório dos XSD usados em tempo de execução para validar antes de transmitir.
    #: Vazio = resolve o pacote instalado (`notasbr/schemas`). Só preencha para apontar outro conjunto.
    nfe_schemas_dir: str = ""

    #: Geração de PDF (`app.danfe.fora_do_laco`): processos por processo da API, criados no primeiro uso, e o prazo de cada
    #: PDF em segundos. Passou, a geração é interrompida. O teto do prazo, somado à espera por vaga, fica abaixo de
    #: `db_idle_tx_timeout_ms`: a requisição segura a conexão do banco enquanto o PDF sai.
    pdf_geracoes_simultaneas: int = Field(default=3, ge=1, le=16)
    pdf_prazo_segundos: float = Field(default=30.0, ge=1, le=90)
    #: Quantas dessas vagas uma empresa ocupa ao mesmo tempo: menos que o total, para sobrar vaga às outras.
    pdf_geracoes_por_empresa: int = Field(default=1, ge=1)
    #: O mesmo para um consumidor, somadas as empresas dele: também menos que o total, e não menos que por empresa.
    #: Os três que não combinam são ajustados, com aviso (`_limites_de_pdf_coerentes`).
    pdf_geracoes_por_consumidor: int = Field(default=2, ge=1)

    #: Chaves adicionais em vigor por empresa. O mesmo teto vale, à parte, para as principais anteriores em sobreposição.
    chaves_ativas_por_empresa: int = Field(default=20, ge=1)

    #: Exportação de XML em lote (ADR 0025). Pedidos ativos (pendentes ou em processamento) por tenant: o limite é
    #: do tenant inteiro, somando dono e acessos delegados — um contador não ocupa o worker do outro sem teto.
    exportacao_max_ativas_por_tenant: int = 2
    #: Documentos candidatos por exportação. Acima disso o pedido falha na coleta e pede um período menor.
    exportacao_max_documentos: int = 50_000
    #: Horas em que o ZIP pronto fica disponível; depois a cópia é apagada (o XML fiscal nunca é).
    exportacao_validade_horas: int = 168
    #: Tamanho de cada parte do ZIP guardado e do bloco lido no download.
    exportacao_parte_bytes: int = 1024 * 1024
    #: Prazo da trava de processamento; vencida sem renovação (worker caiu), outro worker retoma.
    exportacao_trava_segundos: int = 120
    #: Tentativas de processamento antes de o pedido virar `falhou`.
    exportacao_max_tentativas: int = 5

    #: Importação em lote da NFS-e no `/v2`. Linhas por arquivo: a prévia valida todas na própria requisição.
    importacao_max_linhas: int = 1000
    #: Prévias vigentes mais importações em emissão, por tenant: limita o conteúdo de linhas guardado.
    importacao_max_abertas_por_tenant: int = 20
    #: Horas para confirmar a prévia; depois o conteúdo das linhas é apagado.
    importacao_previa_validade_horas: int = 24
    #: Horas em que o CSV das recusadas fica disponível depois de concluída; depois o conteúdo das linhas é apagado.
    importacao_retencao_horas: int = 168
    #: Horas que a linha confirmada espera o envio (autoridade fora, cota); depois vira `nao_emitida`, menos a que já tem
    #: documento.
    importacao_espera_max_horas: int = Field(default=168, ge=1)
    #: Prazo da trava de processamento. Maior que o teto do job do worker (300 s): quem a perdeu já parou.
    importacao_trava_segundos: int = 600
    #: Espera da importação depois de a autoridade não responder, para uma queda dela não consumir as outras linhas.
    importacao_pausa_segundos: int = 60
    #: Falhas internas de uma linha antes de ela virar `nao_emitida`; cota e autoridade fora do ar não contam.
    importacao_max_tentativas: int = 5

    rate_limit_habilitado: bool = False
    rate_limit_por_minuto: int = 60
    #: Fail-closed: com o storage do limitador fora, nega (503) em vez de deixar passar.
    #: Ligado por padrão desde a F1 (risco C2): storage fora era passe livre para todas as rotas, e a
    #: plataforma vai expor transmissão. `RATE_LIMIT_FAIL_CLOSED=false` reverte, com a decisão explícita.
    rate_limit_fail_closed: bool = True

    #: Se `true`, `/health` responde 503 quando o worker não está batendo. Padrão `false`
    #: porque API e worker escalam separado: uma API sem worker continua servindo leitura e
    #: consulta. O estado do worker é sempre **reportado** em `/health`; esta flag decide
    #: apenas se ele **reprova** a readiness.
    readiness_exige_worker: bool = False
    #: Se `True`, hash de XSD divergente **impede o boot** (§84). Padrão `False` porque nem todo schema
    #: tem procedência oficial confirmada: derrubar a API por schema secundário trocaria risco de
    #: integridade por risco de indisponibilidade. A verificação roda de qualquer forma (WARN + log).
    xsd_integridade_strict: bool = False

    # -- CNPJ (Fase 3) ------------------------------------------------
    serpro_cnpj_token: str = ""
    serpro_cnpj_base_url: str = "https://gateway.apiserpro.serpro.gov.br/consulta-cnpj-df-v1"
    cnpj_cache_ttl_seconds: int = 86_400
    cnpj_rate_limit_per_second: int = 5
    cnpj_fallback_enabled: bool = True

    # -- Reforma Tributária (Fase 3) ----------------------------------
    # Alíquota é DADO versionado por competência, não constante de código.
    rtc_cbs_aliquota_2026: Decimal = Field(default=Decimal("0.009"))
    rtc_ibs_aliquota_2026: Decimal = Field(default=Decimal("0.001"))

    # -- webhooks (Fase 5) --------------------------------------------
    #: Prazo **total** de uma entrega, em segundos: resolver o nome, conectar, enviar e receber o status. As tentativas não
    #: são configuráveis: são as 72 h da ONB-060 (`app.webhooks.service.BACKOFF_SEGUNDOS`).
    #: Fora de 1 a 60, vale o limite mais próximo (`_prazo_do_webhook_na_faixa`).
    webhook_timeout_seconds: int = 10

    # -- cofre do A1: conferência ICP-Brasil (ADR 0040) ---------------
    #: Pacote oficial das ACs credenciadas (AC Raiz/ITI). Relativo à raiz do projeto ou absoluto.
    certificado_icp_pacote: str = (
        "sources/oficiais/insumos-2026-12-04/chatgpt-auditoria/complemento-2/ACcompactado.zip"
    )
    #: SHA-512 esperado do pacote: o valor do `hashsha512.txt` oficial publicado ao lado dele. Trocar o pacote
    #: exige trocar este valor junto — pacote que não confere não vira âncora.
    certificado_icp_pacote_sha512: str = (
        "49c27502474199cff376f180356b45263e69dd29a1c905b53bf0cd34f6aae189"
        "44d3d32925eb76d761f0a4d4897e7ff7983966f213dc90e3c2f19fd33ae73040"
    )
    #: Raízes sintéticas em PEM, **só** para desenvolvimento e teste. Recusada com ENVIRONMENT=production.
    certificado_raizes_sinteticas_pem: str = ""
    #: Teto de tempo e de tamanho da consulta de LCR, e quanto tempo o resultado vale em cache.
    certificado_revogacao_timeout_s: float = 5.0
    certificado_revogacao_limite_bytes: int = 30_000_000
    certificado_revogacao_cache_max_s: int = 21_600
    certificado_revogacao_cache_falha_s: int = 300

    # -- derivados ----------------------------------------------------
    @model_validator(mode="before")
    @classmethod
    def _vazia_vale_o_padrao(cls, dados: dict[str, Any]) -> dict[str, Any]:
        """`VARIAVEL=` no `.env` é variável não preenchida. Só em campo que não é texto: em texto, vazio é valor."""
        return {
            nome: valor
            for nome, valor in dados.items()
            if not (
                isinstance(valor, str)
                and not valor.strip()
                and (campo := cls.model_fields.get(nome)) is not None
                and campo.default is not None
                and not isinstance(campo.default, str)
            )
        }

    @field_validator("webhook_timeout_seconds")
    @classmethod
    def _prazo_do_webhook_na_faixa(cls, valor: int) -> int:
        """Qualquer número subia antes de a faixa existir: quem já tem um fora dela continua subindo, com aviso."""
        usado = min(max(valor, 1), 60)
        if usado != valor:
            # Tudo no texto: na partida o log ainda não tem o formato que mostra `extra`.
            logger.warning(
                "WEBHOOK_TIMEOUT_SECONDS=%d está fora da faixa de 1 a 60: vale %d", valor, usado
            )
        return usado

    @model_validator(mode="after")
    def _limites_de_pdf_coerentes(self) -> Self:
        """O limite maior manda no menor: o consumidor cabe no total, com uma vaga de sobra, e a empresa no consumidor.

        O que não cabe desce ao maior valor que cabe, e a API sobe. O aviso é só do que alguém escreveu: o padrão se
        ajusta calado ao total escolhido.
        """
        total = self.pdf_geracoes_simultaneas
        por_consumidor = min(self.pdf_geracoes_por_consumidor, max(1, total - 1))
        por_empresa = min(self.pdf_geracoes_por_empresa, por_consumidor)
        for nome, vale, limite in (
            ("pdf_geracoes_por_consumidor", por_consumidor, f"PDF_GERACOES_SIMULTANEAS={total}"),
            (
                "pdf_geracoes_por_empresa",
                por_empresa,
                f"PDF_GERACOES_POR_CONSUMIDOR={por_consumidor}",
            ),
        ):
            pedido = getattr(self, nome)
            if pedido == vale:
                continue
            if nome in self.model_fields_set:
                logger.warning("%s=%d não cabe em %s: vale %d", nome.upper(), pedido, limite, vale)
            setattr(self, nome, vale)
        return self

    @field_validator("log_level")
    @classmethod
    def _normalizar_nivel(cls, valor: str) -> str:
        nivel = valor.upper().strip()
        if nivel not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"LOG_LEVEL inválido: {valor!r}")
        return nivel

    @field_validator("nfse_danfse_base_url_homologacao", "nfse_danfse_base_url_producao")
    @classmethod
    def _base_do_danfse_https(cls, valor: str) -> str:
        base = valor.strip().rstrip("/")
        if not base:
            return ""
        partes = urlsplit(base)
        if (
            partes.scheme != "https"
            or not partes.hostname
            or partes.username is not None
            or partes.query
            or partes.fragment
        ):
            raise ValueError(
                "a base da API do DANFSe precisa ser https, só com host e caminho (sem usuário, consulta ou fragmento)"
            )
        return base

    @field_validator("admin_servico_origens")
    @classmethod
    def _origens_do_servico(cls, valor: str) -> str:
        for origem in valor.split(","):
            if origem.strip():
                ipaddress.ip_network(origem.strip(), strict=False)
        return valor

    def servico_aceito_de(self, endereco: str | None) -> bool:
        """A chave de serviço é aceita de quem conecta deste endereço? Com a lista preenchida, endereço que não se lê é recusado."""
        redes = [origem.strip() for origem in self.admin_servico_origens.split(",")]
        if not any(redes):
            return True
        try:
            ip = ipaddress.ip_address(endereco or "")
        except ValueError:
            return False
        # Com o servidor ouvindo em IPv6, o endereço IPv4 chega como `::ffff:a.b.c.d`.
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return any(ip in ipaddress.ip_network(rede, strict=False) for rede in redes if rede)

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def is_development(self) -> bool:
        return self.environment in {"development", "test"}

    def master_keys_anteriores(self) -> tuple[bytes, ...]:
        """Chaves aposentadas. Valor malformado é erro, sem mostrar o valor."""
        return tuple(
            decodificar_chave_mestra(parte, nome="MASTER_ENCRYPTION_KEYS_ANTERIORES")
            for parte in self.master_encryption_keys_anteriores.split(",")
            if parte.strip()
        )

    def master_key(self) -> bytes:
        """Resolve a chave-mestra AES-256 (32 bytes).

        - Definida no ambiente: precisa ser base64 de exatamente 32 bytes.
        - Ausente fora de `development` e `test` (staging e produção): erro fatal. Nunca cai em chave padrão.

        Em desenvolvimento/teste sem chave definida, usa uma chave **determinística
        e insegura**, derivada de constante fixa, com aviso no log.

        Por que determinística e não efêmera: API e worker são processos separados
        no `docker-compose`. Com chave efêmera por processo, a API sela o segredo
        de webhook e o worker não consegue abrir (InvalidTag) — foi exatamente o
        defeito observado na verificação da Fase 5. O mesmo aconteceria com o
        certificado A1 na emissão assíncrona.

        A chave fixa é pública de propósito, para que ninguém a confunda com
        segredo: fora de desenvolvimento e teste a variável é obrigatória e o processo
        (API e worker) recusa subir sem ela.
        """
        bruto = self.master_encryption_key.strip()
        if bruto:
            try:
                chave = base64.b64decode(bruto, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(
                    "MASTER_ENCRYPTION_KEY não é base64 válido. Gere com: "
                    'python -c "import base64,os; print(base64.b64encode(os.urandom(32)).decode())"'
                ) from exc
            if len(chave) != 32:
                raise ValueError(
                    f"MASTER_ENCRYPTION_KEY deve ter 32 bytes (AES-256); tem {len(chave)}"
                )
            return chave

        if not self.is_development:
            raise ValueError(
                f"MASTER_ENCRYPTION_KEY é obrigatória quando ENVIRONMENT={self.environment}: só development e "
                "test usam a chave pública de desenvolvimento. Sem chave própria, os certificados A1 não "
                "podem ser selados de forma recuperável."
            )

        # Chave de desenvolvimento: determinística entre processos, derivada de
        # constante pública. NUNCA é usada fora de development e test (bloqueado acima).
        chave_dev = hashlib.sha256(
            b"open_notas_br:chave-de-desenvolvimento:nao-use-em-producao"
        ).digest()
        logger.warning(
            "master_key_ausente_usando_chave_de_desenvolvimento",
            extra={"ambiente": self.environment},
        )
        return chave_dev


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Configuração em cache (uma leitura de ambiente por processo).

    Valor inválido impede a subida, com o nome da variável como ela está no `.env` e sem repetir o valor.
    """
    try:
        return Settings()
    except ValidationError as exc:
        erros = "; ".join(f"{str(e['loc'][0]).upper()}: {e['msg']}" for e in exc.errors())
        raise ValueError(f"configuração inválida: {erros}") from None


def reload_settings() -> Settings:
    """Descarta o cache e relê o ambiente. Usado por testes e por reload em dev."""
    get_settings.cache_clear()
    return get_settings()


def validar_ambiente_de_execucao(conf: Settings) -> None:
    """Recusa subir em produção com dublê ligado.

    Fica **fora** do `model_validator` de propósito: construir `Settings` para inspeção
    (teste, script, diagnóstico) não pode explodir — e explodia, porque o ambiente do CI
    define `NFSE_ADAPTER=mock` e qualquer `Settings(environment="production")` herdava isso.

    O risco que importa é a **aplicação subir** em produção com mock, não alguém ler a
    configuração. Então a checagem acontece no arranque do app.
    """
    if conf.environment == "production" and conf.nfse_adapter == "mock":
        raise ValueError(
            "NFSE_ADAPTER=mock não é permitido com ENVIRONMENT=production. "
            "Use 'sefin' ou remova a variável."
        )
    if conf.environment == "production" and conf.simulacao_fiscal_habilitada:
        raise ValueError(
            "SIMULACAO_FISCAL_HABILITADA=true não é permitido com ENVIRONMENT=production. "
            "Retornos fiscais sintéticos não podem ser habilitados em produção."
        )
    if conf.is_production and conf.sefin_permitir_host_nao_oficial:
        raise ValueError("SEFIN_PERMITIR_HOST_NAO_OFICIAL=true não é permitido em produção.")
    if conf.is_production and conf.certificado_raizes_sinteticas_pem.strip():
        raise ValueError(
            "CERTIFICADO_RAIZES_SINTETICAS_PEM não é permitida em produção (ADR 0040)."
        )
    if conf.is_production and conf.admin_bootstrap_aberto:
        raise ValueError(
            "ADMIN_BOOTSTRAP_ABERTO=true não é permitido em produção: qualquer um criaria empresa. "
            "Use ADMIN_API_TOKEN para a primeira empresa e, depois, um usuário SUPER_ADMIN."
        )
    if conf.is_production and conf.admin_api_key:
        raise ValueError(
            "ADMIN_API_KEY (chave estática) não é aceita em produção: a administração da plataforma passa "
            "pelo token de identidade com o papel SUPER_ADMIN (docs/SEGURANCA/admin-producao.md)."
        )
