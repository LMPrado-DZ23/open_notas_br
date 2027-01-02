"""Um método por rota pública da API (`Cliente.rotas`).

GERADO por `python -m scripts.gerar_sdk_rotas` a partir do `openapi.json`. Não edite à mão: o `--check` do
gate reprova. Os métodos escritos à mão em `notasbr.cliente` continuam sendo a porta recomendada; estes
garantem que nenhuma rota pública fique sem chamada pelo SDK.

Cada método devolve o JSON decodificado, `bytes` (PDF, XML, texto) ou `None` (204), e levanta
`notasbr.cliente.ErroApi` com o `codigo` estável do catálogo quando a API recusa.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol
from urllib.parse import quote

#: Campo de formulário: texto, ou arquivo como `(nome, conteúdo, tipo)`.
CampoFormulario = str | tuple[str, bytes, str]


class Chamar(Protocol):
    """Executa a chamada; implementado por `notasbr.cliente.Cliente`."""

    def __call__(
        self,
        metodo: str,
        caminho: str,
        *,
        consulta: Mapping[str, Any] | None = None,
        corpo: Any = None,
        formulario: Mapping[str, CampoFormulario] | None = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any: ...


def _p(valor: object) -> str:
    """Parâmetro de caminho codificado: `/`, `?` e `#` não mudam a rota chamada."""
    return quote(str(valor), safe="")


class Rotas:
    """500 rotas públicas do contrato, uma por método."""

    def __init__(self, chamar: Chamar) -> None:
        self._chamar = chamar

    def get_api_md(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /api.md` — Referência completa da API em Markdown, gerada do OpenAPI"""
        return self._chamar(
            "GET",
            "/api.md",
            cabecalhos=cabecalhos,
        )

    def get_health(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /health` — Readiness: banco e Redis respondem"""
        return self._chamar(
            "GET",
            "/health",
            cabecalhos=cabecalhos,
        )

    def get_health_live(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /health/live` — Liveness: o processo está de pé"""
        return self._chamar(
            "GET",
            "/health/live",
            cabecalhos=cabecalhos,
        )

    def get_llms_txt(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /llms.txt` — Índice da API para agentes (llms.txt), gerado do OpenAPI"""
        return self._chamar(
            "GET",
            "/llms.txt",
            cabecalhos=cabecalhos,
        )

    def get_v1_apuracoes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/apuracoes` — Lista as apurações do tenant"""
        return self._chamar(
            "GET",
            "/v1/apuracoes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_apuracoes(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/apuracoes` — Consolida a competência (só documentos autorizados)"""
        return self._chamar(
            "POST",
            "/v1/apuracoes",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_apuracoes_por_apuracao_id(
        self,
        apuracao_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/apuracoes/{apuracao_id}` — Detalhe da apuração, com avisos e alíquota usada"""
        return self._chamar(
            "GET",
            f"/v1/apuracoes/{_p(apuracao_id)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_apuracoes_por_apuracao_id_guia(
        self,
        apuracao_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/apuracoes/{apuracao_id}/guia` — Gera a guia **simulada** da apuração (recusada em produção)"""
        return self._chamar(
            "POST",
            f"/v1/apuracoes/{_p(apuracao_id)}/guia",
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe` — Gera e assina um BP-e em homologação (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/bpe",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_ta(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe-ta` — Gera e assina um BP-e TA em homologação (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/bpe-ta",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_ta_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe-ta/emitir` — Emite BP-e TA: confere, numera, gera, assina, valida, transmite e grava o protocolo"""
        return self._chamar(
            "POST",
            "/v1/bpe-ta/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_ta_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe-ta/{chave}` — Situação gravada do BP-e TA"""
        return self._chamar(
            "GET",
            f"/v1/bpe-ta/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_ta_por_chave_consultar(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe-ta/{chave}/consultar` — Consulta a situação do BP-e TA no autorizador e completa a prova"""
        return self._chamar(
            "POST",
            f"/v1/bpe-ta/{_p(chave)}/consultar",
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_ta_por_chave_dabpe(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe-ta/{chave}/dabpe` — DABPE em PDF (Anexo II do MOC); sem protocolo, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v1/bpe-ta/{_p(chave)}/dabpe",
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_ta_por_chave_eventos(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe-ta/{chave}/eventos` — Eventos do BP-e TA gravados aqui, com a prova (procEventoBPe) quando houver"""
        return self._chamar(
            "GET",
            f"/v1/bpe-ta/{_p(chave)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_ta_por_chave_eventos(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe-ta/{chave}/eventos` — Registra evento do BP-e TA (ajuste_bpe_ta, cancelamento, cancelamento_confirmacao_embarque, cancelamento_vinculacao, confirmacao_embarque, fornecimento_nao_realizado, nao_embarque, vinculacao_pagamento) e grava o procEventoBPe"""
        return self._chamar(
            "POST",
            f"/v1/bpe-ta/{_p(chave)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_ta_por_chave_protocolo(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe-ta/{chave}/protocolo` — protBPe: a prova de autorização do BP-e TA (o pacote oficial não traz XSD do processado)"""
        return self._chamar(
            "GET",
            f"/v1/bpe-ta/{_p(chave)}/protocolo",
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_ta_por_chave_xml_assinado(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe-ta/{chave}/xml-assinado` — BPeTA assinado, como foi transmitido"""
        return self._chamar(
            "GET",
            f"/v1/bpe-ta/{_p(chave)}/xml-assinado",
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_tm(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe-tm` — Gera e assina um BP-e TM em homologação (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/bpe-tm",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_tm_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe-tm/emitir` — Emite BP-e TM: confere, numera, gera, assina, valida, transmite e grava o protocolo"""
        return self._chamar(
            "POST",
            "/v1/bpe-tm/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_tm_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe-tm/{chave}` — Situação gravada do BP-e TM"""
        return self._chamar(
            "GET",
            f"/v1/bpe-tm/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_tm_por_chave_consultar(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe-tm/{chave}/consultar` — Consulta a situação do BP-e TM no autorizador e completa a prova"""
        return self._chamar(
            "POST",
            f"/v1/bpe-tm/{_p(chave)}/consultar",
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_tm_por_chave_eventos(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe-tm/{chave}/eventos` — Eventos do BP-e TM gravados aqui, com a prova (procEventoBPe) quando houver"""
        return self._chamar(
            "GET",
            f"/v1/bpe-tm/{_p(chave)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_tm_por_chave_eventos(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe-tm/{chave}/eventos` — Registra evento do BP-e TM (cancelamento, cancelamento_vinculacao, vinculacao_pagamento) e grava o procEventoBPe"""
        return self._chamar(
            "POST",
            f"/v1/bpe-tm/{_p(chave)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_tm_por_chave_xml(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe-tm/{chave}/xml` — XML autorizado do BP-e TM com o protocolo (bpeTMProc)"""
        return self._chamar(
            "GET",
            f"/v1/bpe-tm/{_p(chave)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe/emitir` — Emite BP-e: confere, numera, gera, assina, valida, transmite e grava o protocolo"""
        return self._chamar(
            "POST",
            "/v1/bpe/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_status(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe/status` — Status do serviço do autorizador do BP-e da UF (BPeStatusServico, MOC §4.3)"""
        return self._chamar(
            "GET",
            "/v1/bpe/status",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe/{chave}` — Situação gravada do BP-e (sem ir ao autorizador)"""
        return self._chamar(
            "GET",
            f"/v1/bpe/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_por_chave_consultar(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento, eventos)"""
        return self._chamar(
            "POST",
            f"/v1/bpe/{_p(chave)}/consultar",
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_por_chave_dabpe(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe/{chave}/dabpe` — DABPE em PDF; sem protocolo, com a marca de sem valor fiscal (ou de contingência)"""
        return self._chamar(
            "GET",
            f"/v1/bpe/{_p(chave)}/dabpe",
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_por_chave_eventos(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe/{chave}/eventos` — Eventos do BP-e gravados aqui, com a prova (procEventoBPe) quando houver"""
        return self._chamar(
            "GET",
            f"/v1/bpe/{_p(chave)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v1_bpe_por_chave_eventos(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/bpe/{chave}/eventos` — Registra evento do BP-e (110111, 110115, 110116, 110117, 110300, 110301 ou 112140) e grava o procEventoBPe"""
        return self._chamar(
            "POST",
            f"/v1/bpe/{_p(chave)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_bpe_por_chave_xml(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/bpe/{chave}/xml` — XML autorizado com o protocolo (bpeProc)"""
        return self._chamar(
            "GET",
            f"/v1/bpe/{_p(chave)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v1_cadastro_credenciamento(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/cadastro/credenciamento` — Lista as UFs com roteiro próprio e o estado de cada uma"""
        return self._chamar(
            "GET",
            "/v1/cadastro/credenciamento",
            cabecalhos=cabecalhos,
        )

    def get_v1_cadastro_credenciamento_por_uf(
        self,
        uf: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/cadastro/credenciamento/{uf}` — Passo a passo de credenciamento da UF para um documento"""
        return self._chamar(
            "GET",
            f"/v1/cadastro/credenciamento/{_p(uf)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_cadastro_nfse_cobertura(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/cadastro/nfse/cobertura` — Cobertura da NFS-e nacional: quantos municípios o padrão atende"""
        return self._chamar(
            "GET",
            "/v1/cadastro/nfse/cobertura",
            cabecalhos=cabecalhos,
        )

    def get_v1_cadastro_nfse_municipios(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/cadastro/nfse/municipios` — Municípios de uma UF, priorizados por adesão ao padrão nacional e população"""
        return self._chamar(
            "GET",
            "/v1/cadastro/nfse/municipios",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_capacidades(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/capacidades` — Operações que o motor oferece por documento, UF e ambiente, com o estado de cada uma"""
        return self._chamar(
            "GET",
            "/v1/capacidades",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_cep_por_cep(
        self,
        cep: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/cep/{cep}` — Autopreenche endereço a partir do CEP"""
        return self._chamar(
            "GET",
            f"/v1/cep/{_p(cep)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_cnpj_por_cnpj(
        self,
        cnpj: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/cnpj/{cnpj}` — Consulta e enriquece um CNPJ (cache + fontes públicas)"""
        return self._chamar(
            "GET",
            f"/v1/cnpj/{_p(cnpj)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor` — Consumidor da credencial"""
        return self._chamar(
            "GET",
            "/v1/consumidor",
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_auditoria(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/auditoria` — Trilha de auditoria das ações deste consumidor (mais novas primeiro)"""
        return self._chamar(
            "GET",
            "/v1/consumidor/auditoria",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_credenciais(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/credenciais` — Credenciais do consumidor"""
        return self._chamar(
            "GET",
            "/v1/consumidor/credenciais",
            cabecalhos=cabecalhos,
        )

    def post_v1_consumidor_credenciais(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/consumidor/credenciais` — Emite outra credencial do consumidor (rotação sem janela), com escopos que a atual já tem"""
        return self._chamar(
            "POST",
            "/v1/consumidor/credenciais",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_consumidor_credenciais_por_credencial_id(
        self,
        credencial_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/consumidor/credenciais/{credencial_id}` — Revoga uma credencial do consumidor"""
        return self._chamar(
            "DELETE",
            f"/v1/consumidor/credenciais/{_p(credencial_id)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_tenants(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/tenants` — Tenants que o consumidor alcança (dono ou vinculado)"""
        return self._chamar(
            "GET",
            "/v1/consumidor/tenants",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_consumidor_tenants(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/consumidor/tenants` — Cria tenant deste consumidor e devolve a chave do tenant (uma única vez)"""
        return self._chamar(
            "POST",
            "/v1/consumidor/tenants",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_tenants_por_tenant_id(
        self,
        tenant_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/tenants/{tenant_id}` — Um tenant alcançável"""
        return self._chamar(
            "GET",
            f"/v1/consumidor/tenants/{_p(tenant_id)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_tenants_por_tenant_id_chaves(
        self,
        tenant_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/tenants/{tenant_id}/chaves` — Chaves da empresa: a principal e as adicionais, sem segredo"""
        return self._chamar(
            "GET",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/chaves",
            cabecalhos=cabecalhos,
        )

    def post_v1_consumidor_tenants_por_tenant_id_chaves(
        self,
        tenant_id: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/consumidor/tenants/{tenant_id}/chaves` — Cria uma chave adicional da empresa, sem tocar nas que já existem"""
        return self._chamar(
            "POST",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/chaves",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_consumidor_tenants_por_tenant_id_chaves_por_chave_id(
        self,
        tenant_id: str | int,
        chave_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/consumidor/tenants/{tenant_id}/chaves/{chave_id}` — Revoga uma chave adicional da empresa; as outras continuam valendo"""
        return self._chamar(
            "DELETE",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/chaves/{_p(chave_id)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_tenants_por_tenant_id_empresas(
        self,
        tenant_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/tenants/{tenant_id}/empresas` — Empresas do tenant"""
        return self._chamar(
            "GET",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/empresas",
            cabecalhos=cabecalhos,
        )

    def post_v1_consumidor_tenants_por_tenant_id_empresas(
        self,
        tenant_id: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/consumidor/tenants/{tenant_id}/empresas` — Cria empresa (CNPJ raiz) no tenant — só o consumidor dono"""
        return self._chamar(
            "POST",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/empresas",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_tenants_por_tenant_id_empresas_por_empresa_id(
        self,
        tenant_id: str | int,
        empresa_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}` — Uma empresa"""
        return self._chamar(
            "GET",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/empresas/{_p(empresa_id)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_tenants_por_tenant_id_empresas_por_empresa_id_estabelecimentos(
        self,
        tenant_id: str | int,
        empresa_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos` — Estabelecimentos da empresa"""
        return self._chamar(
            "GET",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/empresas/{_p(empresa_id)}/estabelecimentos",
            cabecalhos=cabecalhos,
        )

    def post_v1_consumidor_tenants_por_tenant_id_empresas_por_empresa_id_estabelecimentos(
        self,
        tenant_id: str | int,
        empresa_id: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos` — Cria estabelecimento (CNPJ completo da raiz da empresa) — só o consumidor dono"""
        return self._chamar(
            "POST",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/empresas/{_p(empresa_id)}/estabelecimentos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_tenants_por_tenant_id_empresas_por_empresa_id_estabelecimentos_por_estabelecimento_id(
        self,
        tenant_id: str | int,
        empresa_id: str | int,
        estabelecimento_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos/{estabelecimento_id}` — Um estabelecimento"""
        return self._chamar(
            "GET",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/empresas/{_p(empresa_id)}/estabelecimentos/{_p(estabelecimento_id)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_consumidor_tenants_por_tenant_id_rotacionar_chave(
        self,
        tenant_id: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/consumidor/tenants/{tenant_id}/rotacionar-chave` — Troca a chave principal da empresa sem a atual (perdida, vencida ou revogada)"""
        return self._chamar(
            "POST",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/rotacionar-chave",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_tenants_por_tenant_id_uso_documentos(
        self,
        tenant_id: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/tenants/{tenant_id}/uso/documentos` — Documentos por mês de uma empresa do consumidor (dono ou vinculado com leitura)"""
        return self._chamar(
            "GET",
            f"/v1/consumidor/tenants/{_p(tenant_id)}/uso/documentos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_uso(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/uso` — Requisições autenticadas por dia, tenant e operação (leitura/escrita)"""
        return self._chamar(
            "GET",
            "/v1/consumidor/uso",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_uso_documentos(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/uso/documentos` — Documentos por mês das empresas do consumidor (dono ou vinculado com leitura)"""
        return self._chamar(
            "GET",
            "/v1/consumidor/uso/documentos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_vinculos(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/vinculos` — Vínculos que tenants autorizaram para este consumidor"""
        return self._chamar(
            "GET",
            "/v1/consumidor/vinculos",
            cabecalhos=cabecalhos,
        )

    def post_v1_consumidor_vinculos_por_vinculo_id_credencial(
        self,
        vinculo_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/consumidor/vinculos/{vinculo_id}/credencial` — Emite a credencial deste consumidor para o tenant do vínculo (uma única vez)"""
        return self._chamar(
            "POST",
            f"/v1/consumidor/vinculos/{_p(vinculo_id)}/credencial",
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_webhook(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/webhook` — Mostra o webhook do consumidor (sem expor o segredo)"""
        return self._chamar(
            "GET",
            "/v1/consumidor/webhook",
            cabecalhos=cabecalhos,
        )

    def post_v1_consumidor_webhook(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/consumidor/webhook` — Configura o webhook do consumidor e devolve o segredo uma única vez"""
        return self._chamar(
            "POST",
            "/v1/consumidor/webhook",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_consumidor_webhook_confirmar_rotacao(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/consumidor/webhook/confirmar-rotacao` — Confirma que o receptor já usa o segredo novo: o anterior deixa de valer"""
        return self._chamar(
            "POST",
            "/v1/consumidor/webhook/confirmar-rotacao",
            cabecalhos=cabecalhos,
        )

    def get_v1_consumidor_webhook_entregas(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/consumidor/webhook/entregas` — Entregas de webhook destinadas a este consumidor"""
        return self._chamar(
            "GET",
            "/v1/consumidor/webhook/entregas",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_contingencia(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/contingencia` — Documentos emitidos em contingência, com prazo de transmissão e situação"""
        return self._chamar(
            "GET",
            "/v1/contingencia",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_contingencia_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/contingencia/{chave}` — Situação da contingência de um documento"""
        return self._chamar(
            "GET",
            f"/v1/contingencia/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_contingencia_por_chave_epec(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/contingencia/{chave}/epec` — (Re)envia o EPEC da NF-e ao Ambiente Nacional"""
        return self._chamar(
            "POST",
            f"/v1/contingencia/{_p(chave)}/epec",
            cabecalhos=cabecalhos,
        )

    def get_v1_contingencia_por_chave_representacao(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/contingencia/{chave}/representacao` — DANFE, DANFE NFC-e, DACTE, DACTE OS, DAMDFE, DANFE-COM, DANF3E, DANFAG, DANFGas ou DABPE do documento em contingência"""
        return self._chamar(
            "GET",
            f"/v1/contingencia/{_p(chave)}/representacao",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_contingencia_por_chave_transmitir(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/contingencia/{chave}/transmitir` — Transmite ao autorizador normal o documento emitido em contingência (mesma chave)"""
        return self._chamar(
            "POST",
            f"/v1/contingencia/{_p(chave)}/transmitir",
            cabecalhos=cabecalhos,
        )

    def get_v1_credenciais_municipais(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/credenciais-municipais` — Listar"""
        return self._chamar(
            "GET",
            "/v1/credenciais-municipais",
            cabecalhos=cabecalhos,
        )

    def post_v1_credenciais_municipais(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/credenciais-municipais` — Salvar"""
        return self._chamar(
            "POST",
            "/v1/credenciais-municipais",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_credenciais_municipais_por_codigo_ibge(
        self,
        codigo_ibge: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/credenciais-municipais/{codigo_ibge}` — Desativar"""
        return self._chamar(
            "DELETE",
            f"/v1/credenciais-municipais/{_p(codigo_ibge)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_dce(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/dce` — Gera e assina uma DC-e em homologação (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/dce",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_dce_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/dce/emitir` — Emite a DC-e: confere, numera, gera, assina, valida, transmite e grava o protocolo"""
        return self._chamar(
            "POST",
            "/v1/dce/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_dce_status(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/dce/status` — Status do serviço do Ambiente Nacional da DCe (DCeStatusServico, sem efeito no banco)"""
        return self._chamar(
            "GET",
            "/v1/dce/status",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_dce_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/dce/{chave}` — Situação gravada da DC-e (sem ir ao autorizador)"""
        return self._chamar(
            "GET",
            f"/v1/dce/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_dce_por_chave_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/dce/{chave}/cancelar` — Cancela a DC-e (evento 110111, sequência 1) e grava o procEventoDCe"""
        return self._chamar(
            "POST",
            f"/v1/dce/{_p(chave)}/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_dce_por_chave_consultar(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/dce/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)"""
        return self._chamar(
            "POST",
            f"/v1/dce/{_p(chave)}/consultar",
            cabecalhos=cabecalhos,
        )

    def get_v1_dce_por_chave_dace(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/dce/{chave}/dace` — DACE em PDF (completa ou resumida); sem protocolo, com a marca de sem valor fiscal ou de contingência"""
        return self._chamar(
            "GET",
            f"/v1/dce/{_p(chave)}/dace",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_dce_por_chave_xml(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/dce/{chave}/xml` — XML autorizado com o protocolo (dceProc)"""
        return self._chamar(
            "GET",
            f"/v1/dce/{_p(chave)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v1_emissoes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/emissoes` — Lista as emissões do tenant"""
        return self._chamar(
            "GET",
            "/v1/emissoes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_emissoes(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/emissoes` — Emite a NFS-e de um serviço (idempotente por idempotency_key)"""
        return self._chamar(
            "POST",
            "/v1/emissoes",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_emissoes_cancelamento_motivos(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/emissoes/cancelamento/motivos` — Motivos de cancelamento aceitos pelo leiaute"""
        return self._chamar(
            "GET",
            "/v1/emissoes/cancelamento/motivos",
            cabecalhos=cabecalhos,
        )

    def get_v1_emissoes_eventos_disponiveis(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/emissoes/eventos/disponiveis` — Tipos de evento que o contribuinte pode registrar"""
        return self._chamar(
            "GET",
            "/v1/emissoes/eventos/disponiveis",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_emissoes_eventos_tipos(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/emissoes/eventos/tipos` — Catálogo dos 16 tipos de evento da NFS-e (do XSD oficial)"""
        return self._chamar(
            "GET",
            "/v1/emissoes/eventos/tipos",
            cabecalhos=cabecalhos,
        )

    def get_v1_emissoes_por_invoice_id(
        self,
        invoice_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/emissoes/{invoice_id}` — Consulta uma emissão, com o XML autorizado"""
        return self._chamar(
            "GET",
            f"/v1/emissoes/{_p(invoice_id)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_emissoes_por_invoice_id_cancelamento(
        self,
        invoice_id: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/emissoes/{invoice_id}/cancelamento` — Cancela a NFS-e autorizada"""
        return self._chamar(
            "POST",
            f"/v1/emissoes/{_p(invoice_id)}/cancelamento",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_emissoes_por_invoice_id_danfse(
        self,
        invoice_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/emissoes/{invoice_id}/danfse` — DANFSe (PDF) gerado do XML autorizado"""
        return self._chamar(
            "GET",
            f"/v1/emissoes/{_p(invoice_id)}/danfse",
            cabecalhos=cabecalhos,
        )

    def post_v1_emissoes_por_invoice_id_eventos(
        self,
        invoice_id: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/emissoes/{invoice_id}/eventos` — Registra um evento do catálogo na NFS-e"""
        return self._chamar(
            "POST",
            f"/v1/emissoes/{_p(invoice_id)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_emissoes_por_invoice_id_reconciliar(
        self,
        invoice_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/emissoes/{invoice_id}/reconciliar` — Consulta a DPS persistida e conclui a emissão travada em PROCESSANDO"""
        return self._chamar(
            "POST",
            f"/v1/emissoes/{_p(invoice_id)}/reconciliar",
            cabecalhos=cabecalhos,
        )

    def get_v1_emissoes_por_invoice_id_representacao(
        self,
        invoice_id: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/emissoes/{invoice_id}/representacao` — Representação impressa do documento (DANFE simplificado, DANFSe)"""
        return self._chamar(
            "GET",
            f"/v1/emissoes/{_p(invoice_id)}/representacao",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_emissoes_por_invoice_id_substituicao(
        self,
        invoice_id: str | int,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/emissoes/{invoice_id}/substituicao` — Substitui a NFS-e por outra (DPS com `subst` no nacional, SubstituirNfse no municipal), idempotente por Idempotency-Key"""
        return self._chamar(
            "POST",
            f"/v1/emissoes/{_p(invoice_id)}/substituicao",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_erros(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/erros` — Lista o catálogo de erros com causa e ação"""
        return self._chamar(
            "GET",
            "/v1/erros",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_erros_por_codigo(
        self,
        codigo: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/erros/{codigo}` — Detalha um código de erro do catálogo"""
        return self._chamar(
            "GET",
            f"/v1/erros/{_p(codigo)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_eu(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/eu` — Quem sou eu, com papéis e permissões"""
        return self._chamar(
            "GET",
            "/v1/eu",
            cabecalhos=cabecalhos,
        )

    def get_v1_exportacoes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/exportacoes` — Exportações que esta credencial alcança"""
        return self._chamar(
            "GET",
            "/v1/exportacoes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_exportacoes(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/exportacoes` — Pede a exportação de XML em lote (processada pelo worker)"""
        return self._chamar(
            "POST",
            "/v1/exportacoes",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_exportacoes_por_exportacao_id(
        self,
        exportacao_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/exportacoes/{exportacao_id}` — Estado, progresso, contagem e arquivo da exportação"""
        return self._chamar(
            "GET",
            f"/v1/exportacoes/{_p(exportacao_id)}",
            cabecalhos=cabecalhos,
        )

    def delete_v1_exportacoes_por_exportacao_id(
        self,
        exportacao_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/exportacoes/{exportacao_id}` — Cancela a exportação e apaga a cópia gerada (o XML fiscal não é tocado)"""
        return self._chamar(
            "DELETE",
            f"/v1/exportacoes/{_p(exportacao_id)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_exportacoes_por_exportacao_id_arquivo(
        self,
        exportacao_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/exportacoes/{exportacao_id}/arquivo` — Baixa o ZIP da exportação (XML byte a byte e manifesto.json com SHA-256 de cada um)"""
        return self._chamar(
            "GET",
            f"/v1/exportacoes/{_p(exportacao_id)}/arquivo",
            cabecalhos=cabecalhos,
        )

    def post_v1_fretes_cotacao(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/fretes/cotacao` — Calcula o frete do carrinho pelo CEP do cliente"""
        return self._chamar(
            "POST",
            "/v1/fretes/cotacao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_fretes_credencial(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/fretes/credencial` — Revoga a autorização do Melhor Envio neste tenant"""
        return self._chamar(
            "DELETE",
            "/v1/fretes/credencial",
            cabecalhos=cabecalhos,
        )

    def get_v1_fretes_oauth_iniciar(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/fretes/oauth/iniciar` — URL para o lojista autorizar o Melhor Envio"""
        return self._chamar(
            "GET",
            "/v1/fretes/oauth/iniciar",
            cabecalhos=cabecalhos,
        )

    def get_v1_fretes_status(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/fretes/status` — Situação da autorização"""
        return self._chamar(
            "GET",
            "/v1/fretes/status",
            cabecalhos=cabecalhos,
        )

    def get_v1_health(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/health` — Readiness: banco e Redis respondem"""
        return self._chamar(
            "GET",
            "/v1/health",
            cabecalhos=cabecalhos,
        )

    def get_v1_health_circuitos(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/health/circuitos` — Circuitos"""
        return self._chamar(
            "GET",
            "/v1/health/circuitos",
            cabecalhos=cabecalhos,
        )

    def get_v1_health_live(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/health/live` — Liveness: o processo está de pé"""
        return self._chamar(
            "GET",
            "/v1/health/live",
            cabecalhos=cabecalhos,
        )

    def post_v1_integra_contador_consultas(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integra-contador/consultas` — Consulta um serviço do Integra Contador (procurações, regime, DEFIS, MEI...)"""
        return self._chamar(
            "POST",
            "/v1/integra-contador/consultas",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_integra_contador_consumo(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/integra-contador/consumo` — Consumo da janela atual contra o teto e o orçamento (consulte antes de gastar)"""
        return self._chamar(
            "GET",
            "/v1/integra-contador/consumo",
            cabecalhos=cabecalhos,
        )

    def post_v1_integra_contador_emissoes(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integra-contador/emissoes` — Gera guia ou documento (DAS do MEI, CCMEI, DAS de excesso) com idempotência e prova"""
        return self._chamar(
            "POST",
            "/v1/integra-contador/emissoes",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_integra_contador_operacoes_por_operacao_id(
        self,
        operacao_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/integra-contador/operacoes/{operacao_id}` — Situação e prova de uma declaração ou guia"""
        return self._chamar(
            "GET",
            f"/v1/integra-contador/operacoes/{_p(operacao_id)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_integra_contador_operacoes_por_operacao_id_reconciliar(
        self,
        operacao_id: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integra-contador/operacoes/{operacao_id}/reconciliar` — Decide a operação sem desfecho consultando a Receita; nunca reenvia"""
        return self._chamar(
            "POST",
            f"/v1/integra-contador/operacoes/{_p(operacao_id)}/reconciliar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_integra_contador_pgdasd_das(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integra-contador/pgdasd/das` — Gera o DAS (mensal, cobrança, processo ou avulso) com idempotência e prova"""
        return self._chamar(
            "POST",
            "/v1/integra-contador/pgdasd/das",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_integra_contador_pgdasd_das_por_numero_das_extrato(
        self,
        numero_das: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato` — Extrato do DAS, em PDF base64 (CONSEXTRATO16)"""
        return self._chamar(
            "GET",
            f"/v1/integra-contador/pgdasd/das/{_p(numero_das)}/extrato",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_integra_contador_pgdasd_declaracoes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/integra-contador/pgdasd/declaracoes` — Índice das declarações e DAS do PGDAS-D por ano-calendário ou período (CONSDECLARACAO13)"""
        return self._chamar(
            "GET",
            "/v1/integra-contador/pgdasd/declaracoes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_integra_contador_pgdasd_declaracoes(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integra-contador/pgdasd/declaracoes` — Transmite a declaração do PGDAS-D (original ou retificadora) com confirmação e idempotência"""
        return self._chamar(
            "POST",
            "/v1/integra-contador/pgdasd/declaracoes",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def post_v1_integra_contador_pgdasd_declaracoes_calculo(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integra-contador/pgdasd/declaracoes/calculo` — Valores devidos pela Receita sem transmitir (TRANSDECLARACAO11 com indicadorTransmissao=false)"""
        return self._chamar(
            "POST",
            "/v1/integra-contador/pgdasd/declaracoes/calculo",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_integra_contador_pgdasd_declaracoes_ultima(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/integra-contador/pgdasd/declaracoes/ultima` — Última declaração e recibo do período, em PDF base64 (CONSULTIMADECREC14)"""
        return self._chamar(
            "GET",
            "/v1/integra-contador/pgdasd/declaracoes/ultima",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_integra_contador_pgdasd_declaracoes_por_numero_declaracao(
        self,
        numero_declaracao: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}` — Declaração e recibo pelo número, em PDF base64 (CONSDECREC15)"""
        return self._chamar(
            "GET",
            f"/v1/integra-contador/pgdasd/declaracoes/{_p(numero_declaracao)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_integra_contador_procuradores_termo(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integra-contador/procuradores/termo` — Envia o termo de autorização do procurador (ENVIOXMLASSINADO81) e guarda o token selado"""
        return self._chamar(
            "POST",
            "/v1/integra-contador/procuradores/termo",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_integra_contador_transmissoes(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integra-contador/transmissoes` — Transmite declaração ou opção (DEFIS, regime, DASN-SIMEI, benefício do MEI) com confirmação"""
        return self._chamar(
            "POST",
            "/v1/integra-contador/transmissoes",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def post_v1_integracoes_brizu_atendimentos(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integracoes/brizu/atendimentos` — Brizu: atendimento pago vira NFS-e"""
        return self._chamar(
            "POST",
            "/v1/integracoes/brizu/atendimentos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_integracoes_dz23_vendas(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/integracoes/dz23/vendas` — DZ23: venda/fatura paga vira NFS-e"""
        return self._chamar(
            "POST",
            "/v1/integracoes/dz23/vendas",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_lotes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/lotes` — Lista os lotes do tenant"""
        return self._chamar(
            "GET",
            "/v1/lotes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_lotes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        formulario: Mapping[str, CampoFormulario] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/lotes` — Importa CSV de emissões e cria o lote"""
        return self._chamar(
            "POST",
            "/v1/lotes",
            consulta=consulta,
            formulario=formulario,
            cabecalhos=cabecalhos,
        )

    def get_v1_lotes_por_lote_id(
        self,
        lote_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/lotes/{lote_id}` — Detalhe do lote com relatório linha a linha"""
        return self._chamar(
            "GET",
            f"/v1/lotes/{_p(lote_id)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_me(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me` — Dados do tenant autenticado"""
        return self._chamar(
            "GET",
            "/v1/me",
            cabecalhos=cabecalhos,
        )

    def get_v1_me_aliquotas_ibscbs_por_ano(
        self,
        ano: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/aliquotas-ibscbs/{ano}` — Alíquotas de IBS/CBS informadas pelo tenant para o ano"""
        return self._chamar(
            "GET",
            f"/v1/me/aliquotas-ibscbs/{_p(ano)}",
            cabecalhos=cabecalhos,
        )

    def put_v1_me_aliquotas_ibscbs_por_ano(
        self,
        ano: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v1/me/aliquotas-ibscbs/{ano}` — Grava as alíquotas de IBS/CBS de um ano sem referência oficial (idempotente)"""
        return self._chamar(
            "PUT",
            f"/v1/me/aliquotas-ibscbs/{_p(ano)}",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_me_aliquotas_ibscbs_por_ano(
        self,
        ano: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/me/aliquotas-ibscbs/{ano}` — Apaga as alíquotas de IBS/CBS informadas para o ano"""
        return self._chamar(
            "DELETE",
            f"/v1/me/aliquotas-ibscbs/{_p(ano)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_me_certificados(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/certificados` — Lista os certificados do tenant"""
        return self._chamar(
            "GET",
            "/v1/me/certificados",
            cabecalhos=cabecalhos,
        )

    def post_v1_me_certificados(
        self,
        *,
        formulario: Mapping[str, CampoFormulario] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/me/certificados` — Envia o certificado A1 (.pfx/.p12) e sela no cofre"""
        return self._chamar(
            "POST",
            "/v1/me/certificados",
            formulario=formulario,
            cabecalhos=cabecalhos,
        )

    def get_v1_me_certificados_saude(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/certificados/saude` — Diagnóstico do certificado ativo"""
        return self._chamar(
            "GET",
            "/v1/me/certificados/saude",
            cabecalhos=cabecalhos,
        )

    def delete_v1_me_certificados_por_certificado_id(
        self,
        certificado_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/me/certificados/{certificado_id}` — Remove o certificado do cofre"""
        return self._chamar(
            "DELETE",
            f"/v1/me/certificados/{_p(certificado_id)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_me_certificados_por_certificado_id_ativar(
        self,
        certificado_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/me/certificados/{certificado_id}/ativar` — Ativa um certificado (desativa os demais)"""
        return self._chamar(
            "POST",
            f"/v1/me/certificados/{_p(certificado_id)}/ativar",
            cabecalhos=cabecalhos,
        )

    def get_v1_me_certificados_por_certificado_id_usos(
        self,
        certificado_id: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/certificados/{certificado_id}/usos` — Histórico de uso do certificado (auditoria)"""
        return self._chamar(
            "GET",
            f"/v1/me/certificados/{_p(certificado_id)}/usos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_me_config_fiscal(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/config-fiscal` — Lista as configurações fiscais do tenant"""
        return self._chamar(
            "GET",
            "/v1/me/config-fiscal",
            cabecalhos=cabecalhos,
        )

    def put_v1_me_config_fiscal(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v1/me/config-fiscal` — Cria ou atualiza a configuração fiscal de um prestador num município"""
        return self._chamar(
            "PUT",
            "/v1/me/config-fiscal",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_me_exportacao(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/exportacao` — Exporta os dados do tenant (portabilidade)"""
        return self._chamar(
            "GET",
            "/v1/me/exportacao",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_me_integra_contador_credencial(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/integra-contador/credencial` — Diz se a credencial do Integra Contador está configurada e de qual contratante (sem segredo)"""
        return self._chamar(
            "GET",
            "/v1/me/integra-contador/credencial",
            cabecalhos=cabecalhos,
        )

    def put_v1_me_integra_contador_credencial(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v1/me/integra-contador/credencial` — Grava (ou troca) a credencial do contrato do Integra Contador; consumer key e secret nunca voltam"""
        return self._chamar(
            "PUT",
            "/v1/me/integra-contador/credencial",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_me_integra_contador_credencial(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/me/integra-contador/credencial` — Apaga a credencial do Integra Contador; idempotente"""
        return self._chamar(
            "DELETE",
            "/v1/me/integra-contador/credencial",
            cabecalhos=cabecalhos,
        )

    def get_v1_me_integra_contador_limites(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/integra-contador/limites` — Teto e orçamento do Integra Contador definidos pelo dono"""
        return self._chamar(
            "GET",
            "/v1/me/integra-contador/limites",
            cabecalhos=cabecalhos,
        )

    def put_v1_me_integra_contador_limites(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v1/me/integra-contador/limites` — Define o teto de requisições e o orçamento do Integra Contador em produção (D37, só o dono)"""
        return self._chamar(
            "PUT",
            "/v1/me/integra-contador/limites",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_me_logos_por_documento(
        self,
        documento: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/logos/{documento}` — Dados do logotipo do emitente (a imagem não volta)"""
        return self._chamar(
            "GET",
            f"/v1/me/logos/{_p(documento)}",
            cabecalhos=cabecalhos,
        )

    def put_v1_me_logos_por_documento(
        self,
        documento: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v1/me/logos/{documento}` — Guarda ou troca o logotipo do emitente que sai nos impressos"""
        return self._chamar(
            "PUT",
            f"/v1/me/logos/{_p(documento)}",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_me_logos_por_documento(
        self,
        documento: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/me/logos/{documento}` — Remove o logotipo do emitente; idempotente"""
        return self._chamar(
            "DELETE",
            f"/v1/me/logos/{_p(documento)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_me_produtores_rurais(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/produtores-rurais` — Séries de emitente pessoa física do tenant"""
        return self._chamar(
            "GET",
            "/v1/me/produtores-rurais",
            cabecalhos=cabecalhos,
        )

    def put_v1_me_produtores_rurais_por_serie(
        self,
        serie: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v1/me/produtores-rurais/{serie}` — Amarra a série 920-969 do tenant a um emitente pessoa física (CPF, UF e IE de produtor)"""
        return self._chamar(
            "PUT",
            f"/v1/me/produtores-rurais/{_p(serie)}",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_me_produtores_rurais_por_serie(
        self,
        serie: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/me/produtores-rurais/{serie}` — Desfaz o vínculo da série ainda não numerada com o emitente pessoa física; idempotente"""
        return self._chamar(
            "DELETE",
            f"/v1/me/produtores-rurais/{_p(serie)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_me_regras_documento(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/regras-documento` — Regras de documento do tenant, em ordem"""
        return self._chamar(
            "GET",
            "/v1/me/regras-documento",
            cabecalhos=cabecalhos,
        )

    def put_v1_me_regras_documento(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v1/me/regras-documento` — Grava a lista de regras gatilho → condição → ação (substitui a anterior)"""
        return self._chamar(
            "PUT",
            "/v1/me/regras-documento",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_me_responsavel_tecnico(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/responsavel-tecnico` — Responsável técnico do tenant e os CSRT gravados (só metadados)"""
        return self._chamar(
            "GET",
            "/v1/me/responsavel-tecnico",
            cabecalhos=cabecalhos,
        )

    def put_v1_me_responsavel_tecnico(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v1/me/responsavel-tecnico` — Grava os dados do responsável técnico (grupo infRespTec) que vão em toda NF-e, NFC-e, CT-e, CT-e OS e MDF-e do tenant"""
        return self._chamar(
            "PUT",
            "/v1/me/responsavel-tecnico",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def put_v1_me_responsavel_tecnico_csrt(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v1/me/responsavel-tecnico/csrt` — Grava (ou troca) um CSRT da UF; o CSRT nunca volta"""
        return self._chamar(
            "PUT",
            "/v1/me/responsavel-tecnico/csrt",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_me_responsavel_tecnico_csrt_por_uf_por_id_csrt(
        self,
        uf: str | int,
        id_csrt: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/me/responsavel-tecnico/csrt/{uf}/{id_csrt}` — Apaga um CSRT (revogado na SEFAZ); idempotente"""
        return self._chamar(
            "DELETE",
            f"/v1/me/responsavel-tecnico/csrt/{_p(uf)}/{_p(id_csrt)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_me_rotacionar_chave(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/me/rotacionar-chave` — Gera nova API key e invalida a anterior"""
        return self._chamar(
            "POST",
            "/v1/me/rotacionar-chave",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_me_uso_documentos(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/uso/documentos` — Documentos da empresa por mês, modelo, direção, ambiente e estado"""
        return self._chamar(
            "GET",
            "/v1/me/uso/documentos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_me_vinculos(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/vinculos` — Vínculos deste tenant"""
        return self._chamar(
            "GET",
            "/v1/me/vinculos",
            cabecalhos=cabecalhos,
        )

    def post_v1_me_vinculos(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/me/vinculos` — Autoriza outro consumidor a operar este tenant (sem duplicar certificado nem numeração)"""
        return self._chamar(
            "POST",
            "/v1/me/vinculos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def delete_v1_me_vinculos_por_vinculo_id(
        self,
        vinculo_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`DELETE /v1/me/vinculos/{vinculo_id}` — Revoga o vínculo; a credencial do consumidor vinculado deixa de valer na hora"""
        return self._chamar(
            "DELETE",
            f"/v1/me/vinculos/{_p(vinculo_id)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_me_webhook(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/webhook` — Mostra a URL configurada (sem expor o segredo)"""
        return self._chamar(
            "GET",
            "/v1/me/webhook",
            cabecalhos=cabecalhos,
        )

    def post_v1_me_webhook(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/me/webhook` — Configura a URL de webhook e devolve o segredo uma única vez"""
        return self._chamar(
            "POST",
            "/v1/me/webhook",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_me_webhook_confirmar_rotacao(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/me/webhook/confirmar-rotacao` — Confirma que o receptor já usa o segredo novo: o anterior deixa de valer (ONB-060)"""
        return self._chamar(
            "POST",
            "/v1/me/webhook/confirmar-rotacao",
            cabecalhos=cabecalhos,
        )

    def get_v1_me_webhook_entregas(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/me/webhook/entregas` — Lista as entregas de webhook do tenant"""
        return self._chamar(
            "GET",
            "/v1/me/webhook/entregas",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_municipios(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/municipios` — Listar"""
        return self._chamar(
            "GET",
            "/v1/municipios",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_municipios_por_codigo_ibge(
        self,
        codigo_ibge: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/municipios/{codigo_ibge}` — Obter"""
        return self._chamar(
            "GET",
            f"/v1/municipios/{_p(codigo_ibge)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_nf3e_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nf3e/emitir` — Emite a NF3e: numera, confere, assina, valida no XSD, transmite e grava a prova"""
        return self._chamar(
            "POST",
            "/v1/nf3e/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_nf3e_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nf3e/{chave}` — Situação da NF3e gravada neste tenant"""
        return self._chamar(
            "GET",
            f"/v1/nf3e/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_nf3e_por_chave_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nf3e/{chave}/cancelar` — Cancela a NF3e autorizada (evento 110111)"""
        return self._chamar(
            "POST",
            f"/v1/nf3e/{_p(chave)}/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nf3e_por_chave_consultar(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nf3e/{chave}/consultar` — Consulta a NF3e no autorizador (NF3eConsulta) e grava o veredito com prova; nunca reenvia"""
        return self._chamar(
            "POST",
            f"/v1/nf3e/{_p(chave)}/consultar",
            cabecalhos=cabecalhos,
        )

    def get_v1_nf3e_por_chave_pdf(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nf3e/{chave}/pdf` — DANF3E gerado do XML guardado (sem prova, com a marca de sem valor fiscal)"""
        return self._chamar(
            "GET",
            f"/v1/nf3e/{_p(chave)}/pdf",
            cabecalhos=cabecalhos,
        )

    def get_v1_nf3e_por_chave_xml(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nf3e/{chave}/xml` — XML da NF3e gravada (nf3eProc quando autorizada; o assinado quando não)"""
        return self._chamar(
            "GET",
            f"/v1/nf3e/{_p(chave)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfag(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfag` — Gera e assina uma NFAg em homologação (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/nfag",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfag_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfag/emitir` — Emite NFAg: confere, numera, gera, assina, valida, transmite e grava o protocolo"""
        return self._chamar(
            "POST",
            "/v1/nfag/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfag_status_servico(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfag/status-servico` — Status do serviço de autorização da NFAg na UF (NFAgStatusServico, MOC §4.4)"""
        return self._chamar(
            "GET",
            "/v1/nfag/status-servico",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfag_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfag/{chave}` — Situação gravada da NFAg (sem ir ao autorizador)"""
        return self._chamar(
            "GET",
            f"/v1/nfag/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfag_por_chave_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfag/{chave}/cancelar` — Cancela a NFAg (evento 110111, sequência 1) e grava o procEventoNFAg"""
        return self._chamar(
            "POST",
            f"/v1/nfag/{_p(chave)}/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfag_por_chave_cancelar_vinculacao(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfag/{chave}/cancelar-vinculacao` — Cancela uma vinculação de pagamento registrada (evento 110301, NT 2026.001 v1.01 §4)"""
        return self._chamar(
            "POST",
            f"/v1/nfag/{_p(chave)}/cancelar-vinculacao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfag_por_chave_consultar(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfag/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)"""
        return self._chamar(
            "POST",
            f"/v1/nfag/{_p(chave)}/consultar",
            cabecalhos=cabecalhos,
        )

    def get_v1_nfag_por_chave_danfag(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfag/{chave}/danfag` — DANFAG em PDF; sem protocolo, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v1/nfag/{_p(chave)}/danfag",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfag_por_chave_vincular_pagamento(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfag/{chave}/vincular-pagamento` — Vincula pagamentos à NFAg autorizada (evento 110300, NT 2026.001 v1.01 §3)"""
        return self._chamar(
            "POST",
            f"/v1/nfag/{_p(chave)}/vincular-pagamento",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfag_por_chave_xml(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfag/{chave}/xml` — XML autorizado com o protocolo (nfagProc)"""
        return self._chamar(
            "GET",
            f"/v1/nfag/{_p(chave)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/emitir` — Emite NFC-e modelo 65 usando transporte injetável"""
        return self._chamar(
            "POST",
            "/v1/nfce/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfce_epec_servicos(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfce/epec/servicos` — Serviços do EPEC da NFC-e (SEFAZ-SP): endereço da fonte e pendências (não consulta a SEFAZ)"""
        return self._chamar(
            "GET",
            "/v1/nfce/epec/servicos",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_gerar(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/gerar` — Gera e assina NFC-e (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/nfce/gerar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfce_por_chave_cancelamento(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfce/{chave}/cancelamento` — Cancelamento da NFC-e: o pedido e a situação real do evento 110111 (prova gravada)"""
        return self._chamar(
            "GET",
            f"/v1/nfce/{_p(chave)}/cancelamento",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_por_chave_cancelamento(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/{chave}/cancelamento` — Cancela a NFC-e (evento 110111) — transmite ao autorizador, com a prova gravada"""
        return self._chamar(
            "POST",
            f"/v1/nfce/{_p(chave)}/cancelamento",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_por_chave_cancelamento_substituicao(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/{chave}/cancelamento-substituicao` — Cancela a NFC-e por substituição (evento 110112, NT 2018.004) — transmite ao autorizador"""
        return self._chamar(
            "POST",
            f"/v1/nfce/{_p(chave)}/cancelamento-substituicao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_por_chave_cancelamento_preparar(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/{chave}/cancelamento/preparar` — Prepara e assina localmente o evento de cancelamento NFC-e, sem transmissão"""
        return self._chamar(
            "POST",
            f"/v1/nfce/{_p(chave)}/cancelamento/preparar",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_por_chave_cancelamento_simular(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/{chave}/cancelamento/simular` — Registra retorno sintético do cancelamento NFC-e, sem autorização fiscal"""
        return self._chamar(
            "POST",
            f"/v1/nfce/{_p(chave)}/cancelamento/simular",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfce_por_chave_recibo(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfce/{chave}/recibo` — Consulta o estado local do recibo NFC-e"""
        return self._chamar(
            "GET",
            f"/v1/nfce/{_p(chave)}/recibo",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_por_chave_recibo(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/{chave}/recibo` — Enfileira consulta local do recibo NFC-e, sem transmissão"""
        return self._chamar(
            "POST",
            f"/v1/nfce/{_p(chave)}/recibo",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_por_chave_recibo_simular(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/{chave}/recibo/simular` — Registra retorno sintético do recibo NFC-e, sem autorização fiscal"""
        return self._chamar(
            "POST",
            f"/v1/nfce/{_p(chave)}/recibo/simular",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_por_chave_reconciliar(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/{chave}/reconciliar` — Reconcilia NFC-e sem confirmação: consulta a chave e grava o veredito"""
        return self._chamar(
            "POST",
            f"/v1/nfce/{_p(chave)}/reconciliar",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfce_por_chave_regularizacao(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfce/{chave}/regularizacao` — Estado da regularização da NFC-e off-line (a linha que o worker e a rota de transmissão atualizam)"""
        return self._chamar(
            "GET",
            f"/v1/nfce/{_p(chave)}/regularizacao",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_por_chave_regularizacao(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/{chave}/regularizacao` — Regulariza agora a NFC-e off-line, pelo mesmo caminho do worker (transmite com a mesma chave)"""
        return self._chamar(
            "POST",
            f"/v1/nfce/{_p(chave)}/regularizacao",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfce_por_chave_regularizacao_simular(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfce/{chave}/regularizacao/simular` — Registra retorno sintético da regularização, sem autorização fiscal"""
        return self._chamar(
            "POST",
            f"/v1/nfce/{_p(chave)}/regularizacao/simular",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfce_por_chave_situacao(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfce/{chave}/situacao` — Consulta a situação da NFC-e modelo 65 na SEFAZ"""
        return self._chamar(
            "GET",
            f"/v1/nfce/{_p(chave)}/situacao",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfcom(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfcom` — Gera e assina uma NFCom em homologação (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/nfcom",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfcom_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfcom/emitir` — Emite NFCom: confere, numera, gera, assina, valida, transmite e grava o protocolo"""
        return self._chamar(
            "POST",
            "/v1/nfcom/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfcom_status_servico(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfcom/status-servico` — Status do serviço de autorização da NFCom na UF (NFComStatusServico; não emite)"""
        return self._chamar(
            "GET",
            "/v1/nfcom/status-servico",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfcom_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfcom/{chave}` — Situação gravada da NFCom (sem ir ao autorizador)"""
        return self._chamar(
            "GET",
            f"/v1/nfcom/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfcom_por_chave_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfcom/{chave}/cancelar` — Cancela a NFCom (evento 110111, sequência 1) e grava o procEventoNFCom"""
        return self._chamar(
            "POST",
            f"/v1/nfcom/{_p(chave)}/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfcom_por_chave_cancelar_vinculacao(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfcom/{chave}/cancelar-vinculacao` — Cancela uma vinculação de pagamento registrada (evento 110301, NT NFCom 2026.001 v1.01 §4)"""
        return self._chamar(
            "POST",
            f"/v1/nfcom/{_p(chave)}/cancelar-vinculacao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfcom_por_chave_consultar(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfcom/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)"""
        return self._chamar(
            "POST",
            f"/v1/nfcom/{_p(chave)}/consultar",
            cabecalhos=cabecalhos,
        )

    def get_v1_nfcom_por_chave_danfecom(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfcom/{chave}/danfecom` — DANFE-COM em PDF; sem protocolo, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v1/nfcom/{_p(chave)}/danfecom",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfcom_por_chave_vincular_pagamento(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfcom/{chave}/vincular-pagamento` — Vincula pagamentos à NFCom autorizada (evento 110300, NT NFCom 2026.001 v1.01 §3)"""
        return self._chamar(
            "POST",
            f"/v1/nfcom/{_p(chave)}/vincular-pagamento",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfcom_por_chave_xml(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfcom/{chave}/xml` — XML autorizado com o protocolo (nfcomProc)"""
        return self._chamar(
            "GET",
            f"/v1/nfcom/{_p(chave)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_dfe_consultar(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/dfe/consultar` — Consulta a distribuição DF-e no Ambiente Nacional e grava o que voltou"""
        return self._chamar(
            "POST",
            "/v1/nfe/dfe/consultar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfe_dfe_controle(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfe/dfe/controle` — Último NSU, lacunas e intervalos pulados; lacunas vazias não provam que nada falta"""
        return self._chamar(
            "GET",
            "/v1/nfe/dfe/controle",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfe_dfe_recebidos(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfe/dfe/recebidos` — Documentos fiscais recebidos por distribuição DF-e, do NSU mais recente"""
        return self._chamar(
            "GET",
            "/v1/nfe/dfe/recebidos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfe_documentos(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfe/documentos` — Lista as NF-e emitidas por este tenant (mais recentes primeiro)"""
        return self._chamar(
            "GET",
            "/v1/nfe/documentos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/emitir` — Emite a NF-e: reserva número, assina, valida e transmite"""
        return self._chamar(
            "POST",
            "/v1/nfe/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_gerar(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/gerar` — Gera e assina a NF-e (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/nfe/gerar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_inutilizacao(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/inutilizacao` — Inutiliza faixa de numeração de NF-e ou NFC-e (transmite ao autorizador)"""
        return self._chamar(
            "POST",
            "/v1/nfe/inutilizacao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_recibos_por_recibo(
        self,
        recibo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/recibos/{recibo}` — Consulta o recibo do lote assíncrono e aplica o desfecho nos documentos"""
        return self._chamar(
            "POST",
            f"/v1/nfe/recibos/{_p(recibo)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfe_status(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfe/status` — Consulta o status do serviço de autorização de NF-e (não emite)"""
        return self._chamar(
            "GET",
            "/v1/nfe/status",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_por_chave_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/{chave}/cancelar` — Cancela a NF-e (evento 110111) — transmite ao autorizador"""
        return self._chamar(
            "POST",
            f"/v1/nfe/{_p(chave)}/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_por_chave_carta_correcao(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/{chave}/carta-correcao` — Registra carta de correção (evento 110110) — transmite ao autorizador"""
        return self._chamar(
            "POST",
            f"/v1/nfe/{_p(chave)}/carta-correcao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfe_por_chave_danfe(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfe/{chave}/danfe` — Gera o DANFE (PDF) de uma NF-e autorizada"""
        return self._chamar(
            "GET",
            f"/v1/nfe/{_p(chave)}/danfe",
            cabecalhos=cabecalhos,
        )

    def get_v1_nfe_por_chave_eventos_rtc(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfe/{chave}/eventos-rtc` — Histórico de eventos da reforma registrados do tenant para a chave"""
        return self._chamar(
            "GET",
            f"/v1/nfe/{_p(chave)}/eventos-rtc",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_por_chave_eventos_rtc(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/{chave}/eventos-rtc` — Registra um evento da reforma (IBS/CBS) na NF-e já emitida"""
        return self._chamar(
            "POST",
            f"/v1/nfe/{_p(chave)}/eventos-rtc",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfe_por_chave_manifestacoes(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfe/{chave}/manifestacoes` — Histórico de manifestações registradas do tenant para a chave"""
        return self._chamar(
            "GET",
            f"/v1/nfe/{_p(chave)}/manifestacoes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_por_chave_manifestar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/{chave}/manifestar` — Manifesta ao autorizador uma NF-e recebida (ciência, confirmação, desconhecimento, não realizada)"""
        return self._chamar(
            "POST",
            f"/v1/nfe/{_p(chave)}/manifestar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfe_por_chave_reconciliar(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfe/{chave}/reconciliar` — Reconcilia documento sem confirmação: consulta a chave e grava o veredito"""
        return self._chamar(
            "POST",
            f"/v1/nfe/{_p(chave)}/reconciliar",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfe_por_chave_situacao(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfe/{chave}/situacao` — Consulta a situação da NF-e na SEFAZ"""
        return self._chamar(
            "GET",
            f"/v1/nfe/{_p(chave)}/situacao",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfgas(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfgas` — Gera e assina uma NFGás em homologação (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/nfgas",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfgas_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfgas/emitir` — Emite NFGás: confere, numera, gera, assina, valida, transmite e grava o protocolo"""
        return self._chamar(
            "POST",
            "/v1/nfgas/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfgas_status_servico(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfgas/status-servico` — Status do serviço de autorização da NFGás na UF (NFGasStatusServico, MOC §4.4)"""
        return self._chamar(
            "GET",
            "/v1/nfgas/status-servico",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfgas_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfgas/{chave}` — Situação gravada da NFGás (sem ir ao autorizador)"""
        return self._chamar(
            "GET",
            f"/v1/nfgas/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfgas_por_chave_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfgas/{chave}/cancelar` — Cancela a NFGás (evento 110111, sequência 1) e grava o procEventoNFGas"""
        return self._chamar(
            "POST",
            f"/v1/nfgas/{_p(chave)}/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfgas_por_chave_cancelar_vinculacao(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfgas/{chave}/cancelar-vinculacao` — Cancela uma vinculação de pagamento registrada (evento 110301, NT 2026.001 v1.01 §4)"""
        return self._chamar(
            "POST",
            f"/v1/nfgas/{_p(chave)}/cancelar-vinculacao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_nfgas_por_chave_consultar(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfgas/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)"""
        return self._chamar(
            "POST",
            f"/v1/nfgas/{_p(chave)}/consultar",
            cabecalhos=cabecalhos,
        )

    def get_v1_nfgas_por_chave_danfgas(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfgas/{chave}/danfgas` — DANFGas em PDF; sem protocolo, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v1/nfgas/{_p(chave)}/danfgas",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfgas_por_chave_vincular_pagamento(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfgas/{chave}/vincular-pagamento` — Vincula pagamentos à NFGás autorizada (evento 110300, NT 2026.001 v1.01 §3)"""
        return self._chamar(
            "POST",
            f"/v1/nfgas/{_p(chave)}/vincular-pagamento",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfgas_por_chave_xml(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfgas/{chave}/xml` — XML autorizado com o protocolo (nfgasProc)"""
        return self._chamar(
            "GET",
            f"/v1/nfgas/{_p(chave)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfse_lotes_rps(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfse/lotes-rps` — Envia um lote de RPS ao município (RecepcionarLoteRps, assíncrono)"""
        return self._chamar(
            "POST",
            "/v1/nfse/lotes-rps",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfse_lotes_rps_por_lote_id(
        self,
        lote_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfse/lotes-rps/{lote_id}` — Situação do lote de RPS e de cada item, sem consultar o município"""
        return self._chamar(
            "GET",
            f"/v1/nfse/lotes-rps/{_p(lote_id)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_nfse_lotes_rps_por_lote_id_consultar(
        self,
        lote_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/nfse/lotes-rps/{lote_id}/consultar` — Consulta o município (ConsultarLoteRps) e conclui as notas do lote já processado"""
        return self._chamar(
            "POST",
            f"/v1/nfse/lotes-rps/{_p(lote_id)}/consultar",
            cabecalhos=cabecalhos,
        )

    def get_v1_nfse_municipal_faixa(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfse/municipal/faixa` — NFS-e do tenant entre dois números (ConsultarNfsePorFaixa)"""
        return self._chamar(
            "GET",
            "/v1/nfse/municipal/faixa",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfse_municipal_prestadas(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfse/municipal/prestadas` — NFS-e prestadas pelo tenant no município (ConsultarNfseServicoPrestado)"""
        return self._chamar(
            "GET",
            "/v1/nfse/municipal/prestadas",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_nfse_municipal_tomadas(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/nfse/municipal/tomadas` — NFS-e em que o tenant é tomador ou intermediário (ConsultarNfseServicoTomado)"""
        return self._chamar(
            "GET",
            "/v1/nfse/municipal/tomadas",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_rejeicoes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/rejeicoes` — Lista as rejeições do autorizador com causa, ação e se repetir adianta"""
        return self._chamar(
            "GET",
            "/v1/rejeicoes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_rejeicoes_por_modelo_por_codigo(
        self,
        modelo: str | int,
        codigo: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/rejeicoes/{modelo}/{codigo}` — Detalha um código de rejeição do modelo"""
        return self._chamar(
            "GET",
            f"/v1/rejeicoes/{_p(modelo)}/{_p(codigo)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_representacoes(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/representacoes` — Lista as representações impressas disponíveis"""
        return self._chamar(
            "GET",
            "/v1/representacoes",
            cabecalhos=cabecalhos,
        )

    def post_v1_representacoes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        formulario: Mapping[str, CampoFormulario] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/representacoes` — Gera DANFE ou etiquetas a partir do XML autorizado"""
        return self._chamar(
            "POST",
            "/v1/representacoes",
            consulta=consulta,
            formulario=formulario,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_cclasstrib_por_codigo(
        self,
        codigo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/cclasstrib/{codigo}` — Consulta um cClassTrib do IBS e da CBS por data (IT 2025.002 v1.80)"""
        return self._chamar(
            "GET",
            f"/v1/tabelas/cclasstrib/{_p(codigo)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_cest(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/cest` — Busca CEST por código, NCM ou descrição (só vigente)"""
        return self._chamar(
            "GET",
            "/v1/tabelas/cest",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_cest_por_codigo(
        self,
        codigo: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/cest/{codigo}` — Consulta um CEST por código (inclui revogado, com a flag)"""
        return self._chamar(
            "GET",
            f"/v1/tabelas/cest/{_p(codigo)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_cfop(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/cfop` — Busca CFOP por código ou descrição (só vigente)"""
        return self._chamar(
            "GET",
            "/v1/tabelas/cfop",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_cfop_por_codigo(
        self,
        codigo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/cfop/{codigo}` — Consulta um CFOP por código (com vigência; inclui revogado, com a flag)"""
        return self._chamar(
            "GET",
            f"/v1/tabelas/cfop/{_p(codigo)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_imposto_seletivo_classificacoes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/imposto-seletivo/classificacoes` — Lista CST-IS e cClassTribIS vigentes na data"""
        return self._chamar(
            "GET",
            "/v1/tabelas/imposto-seletivo/classificacoes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_imposto_seletivo_classificacoes_por_codigo(
        self,
        codigo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/imposto-seletivo/classificacoes/{codigo}` — Consulta um cClassTribIS por código e data"""
        return self._chamar(
            "GET",
            f"/v1/tabelas/imposto-seletivo/classificacoes/{_p(codigo)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_imposto_seletivo_conferencia(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/imposto-seletivo/conferencia` — Confere CST-IS, cClassTribIS, NCM e documento contra as tabelas da data"""
        return self._chamar(
            "GET",
            "/v1/tabelas/imposto-seletivo/conferencia",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_imposto_seletivo_ncm_por_ncm(
        self,
        ncm: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/imposto-seletivo/ncm/{ncm}` — Alíquotas do Imposto Seletivo do NCM, uma linha por EX da TIPI"""
        return self._chamar(
            "GET",
            f"/v1/tabelas/imposto-seletivo/ncm/{_p(ncm)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_nbs(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/nbs` — Busca NBS por código ou descrição"""
        return self._chamar(
            "GET",
            "/v1/tabelas/nbs",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_nbs_por_codigo(
        self,
        codigo: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/nbs/{codigo}` — Consulta uma NBS por código"""
        return self._chamar(
            "GET",
            f"/v1/tabelas/nbs/{_p(codigo)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_ncm(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/ncm` — Busca NCM por código ou descrição"""
        return self._chamar(
            "GET",
            "/v1/tabelas/ncm",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tabelas_ncm_por_codigo(
        self,
        codigo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tabelas/ncm/{codigo}` — Consulta um NCM por código (com vigência)"""
        return self._chamar(
            "GET",
            f"/v1/tabelas/ncm/{_p(codigo)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tax_aliquotas(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tax/aliquotas` — Alíquotas de referência de IBS/CBS por ano"""
        return self._chamar(
            "GET",
            "/v1/tax/aliquotas",
            cabecalhos=cabecalhos,
        )

    def get_v1_tax_aliquotas_por_ano(
        self,
        ano: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tax/aliquotas/{ano}` — Alíquota de referência de um ano específico"""
        return self._chamar(
            "GET",
            f"/v1/tax/aliquotas/{_p(ano)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_tax_audit(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tax/audit` — Listar Por Trace"""
        return self._chamar(
            "GET",
            "/v1/tax/audit",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tax_audit_por_registro_id(
        self,
        registro_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tax/audit/{registro_id}` — Obter Laudo"""
        return self._chamar(
            "GET",
            f"/v1/tax/audit/{_p(registro_id)}",
            cabecalhos=cabecalhos,
        )

    def get_v1_tax_audit_por_registro_id_integridade(
        self,
        registro_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tax/audit/{registro_id}/integridade` — Verificar Laudo"""
        return self._chamar(
            "GET",
            f"/v1/tax/audit/{_p(registro_id)}/integridade",
            cabecalhos=cabecalhos,
        )

    def get_v1_tax_classificacoes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tax/classificacoes` — Catálogo de classificação tributária do IBS/CBS (cClassTrib)"""
        return self._chamar(
            "GET",
            "/v1/tax/classificacoes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_tax_classificacoes_catalogo(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tax/classificacoes/catalogo` — Procedência e tamanho do catálogo de classificações"""
        return self._chamar(
            "GET",
            "/v1/tax/classificacoes/catalogo",
            cabecalhos=cabecalhos,
        )

    def get_v1_tax_classificacoes_por_codigo(
        self,
        codigo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tax/classificacoes/{codigo}` — Consulta uma classificação pelo código"""
        return self._chamar(
            "GET",
            f"/v1/tax/classificacoes/{_p(codigo)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_tax_simular(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/tax/simular` — Simula CBS e IBS de uma NFS-e com parâmetros explícitos"""
        return self._chamar(
            "POST",
            "/v1/tax/simular",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_tenants(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tenants` — Lista tenants (administrativo)"""
        return self._chamar(
            "GET",
            "/v1/tenants",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_tenants(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/tenants` — Cria um tenant e devolve a API key (uma única vez)"""
        return self._chamar(
            "POST",
            "/v1/tenants",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_transportes_consulta(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/transportes/consulta` — Consulta por chave de CT-e, CT-e OS ou MDF-e e reconcilia o documento"""
        return self._chamar(
            "GET",
            "/v1/transportes/consulta",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte` — Gera e assina um CT-e (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/transportes/cte",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_os(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte-os` — Gera e assina um CT-e OS (modelo 67; não transmite)"""
        return self._chamar(
            "POST",
            "/v1/transportes/cte-os",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_os_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte-os/emitir` — Emite CT-e OS: gera, assina, valida, transmite (CTeRecepcaoOSV4) e persiste o protocolo"""
        return self._chamar(
            "POST",
            "/v1/transportes/cte-os/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_transportes_cte_os_por_chave(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/transportes/cte-os/{chave}` — Situação do CT-e OS gravado neste tenant, com os eventos"""
        return self._chamar(
            "GET",
            f"/v1/transportes/cte-os/{_p(chave)}",
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_os_por_chave_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte-os/{chave}/cancelar` — Cancela um CT-e OS autorizado (evento 110111)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte-os/{_p(chave)}/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_os_por_chave_carta_correcao(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte-os/{chave}/carta-correcao` — Registra carta de correção de um CT-e OS autorizado (evento 110110)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte-os/{_p(chave)}/carta-correcao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_os_por_chave_desacordo(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte-os/{chave}/desacordo` — Tomador declara a prestação do CT-e OS recebido em desacordo (evento 610110)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte-os/{_p(chave)}/desacordo",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_os_por_chave_desacordo_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte-os/{chave}/desacordo/cancelar` — Tomador cancela o desacordo do CT-e OS recebido (evento 610111)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte-os/{_p(chave)}/desacordo/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_os_por_chave_gtv(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte-os/{chave}/gtv` — Evento 110170 (informações da GTV), revogado pela NT CT-e 2023.001: EVENTO_REVOGADO; só a repetição do que já foi registrado devolve o gravado"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte-os/{_p(chave)}/gtv",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_transportes_cte_os_por_chave_xml(
        self,
        chave: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/transportes/cte-os/{chave}/xml` — XML do CT-e OS gravado neste tenant (cteOSProc quando autorizado)"""
        return self._chamar(
            "GET",
            f"/v1/transportes/cte-os/{_p(chave)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_simplificado(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte-simplificado` — Gera e assina um CT-e Simplificado (modelo 57, tpCTe 5 ou 6; não transmite)"""
        return self._chamar(
            "POST",
            "/v1/transportes/cte-simplificado",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_simplificado_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte-simplificado/emitir` — Emite CT-e Simplificado: gera, assina, valida, transmite (CTeRecepcaoSimpV4) e persiste o protocolo"""
        return self._chamar(
            "POST",
            "/v1/transportes/cte-simplificado/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/emitir` — Emite CT-e: gera, assina, valida, transmite e persiste o protocolo"""
        return self._chamar(
            "POST",
            "/v1/transportes/cte/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_por_chave_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/{chave}/cancelar` — Cancela um CT-e autorizado (evento 110111)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte/{_p(chave)}/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_por_chave_carta_correcao(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/{chave}/carta-correcao` — Registra carta de correção de um CT-e autorizado (evento 110110)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte/{_p(chave)}/carta-correcao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_por_chave_comprovante_entrega(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/{chave}/comprovante-entrega` — Registra o comprovante de entrega de um CT-e autorizado (evento 110180)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte/{_p(chave)}/comprovante-entrega",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_por_chave_comprovante_entrega_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar` — Cancela o comprovante de entrega de um CT-e (evento 110181)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte/{_p(chave)}/comprovante-entrega/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_por_chave_desacordo(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/{chave}/desacordo` — Tomador declara a prestação do CT-e recebido em desacordo (evento 610110)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte/{_p(chave)}/desacordo",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_por_chave_desacordo_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/{chave}/desacordo/cancelar` — Tomador cancela o desacordo do CT-e recebido (evento 610111)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte/{_p(chave)}/desacordo/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_por_chave_insucesso_entrega(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/{chave}/insucesso-entrega` — Registra o insucesso na entrega de um CT-e autorizado (evento 110190)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte/{_p(chave)}/insucesso-entrega",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_por_chave_insucesso_entrega_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar` — Cancela o insucesso na entrega de um CT-e (evento 110191)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte/{_p(chave)}/insucesso-entrega/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_cte_por_chave_registro_multimodal(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/cte/{chave}/registro-multimodal` — Registra informações do multimodal num CT-e multimodal autorizado (evento 110160)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/cte/{_p(chave)}/registro-multimodal",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe` — Gera e assina um MDF-e (não transmite)"""
        return self._chamar(
            "POST",
            "/v1/transportes/mdfe",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe_distribuicao_consultar(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe/distribuicao/consultar` — Consulta a distribuição DF-e do MDF-e (MDFeDistribuicaoDFe) e grava o que voltou"""
        return self._chamar(
            "POST",
            "/v1/transportes/mdfe/distribuicao/consultar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_transportes_mdfe_distribuicao_controle(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/transportes/mdfe/distribuicao/controle` — Último NSU, lacunas e espera da distribuição DF-e do MDF-e, por interessado e ambiente"""
        return self._chamar(
            "GET",
            "/v1/transportes/mdfe/distribuicao/controle",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v1_transportes_mdfe_distribuicao_recebidos(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/transportes/mdfe/distribuicao/recebidos` — MDF-e e eventos recebidos por distribuição DF-e, do NSU mais recente"""
        return self._chamar(
            "GET",
            "/v1/transportes/mdfe/distribuicao/recebidos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe_emitir(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe/emitir` — Emite MDF-e: gera, assina, valida, transmite e persiste o protocolo"""
        return self._chamar(
            "POST",
            "/v1/transportes/mdfe/emitir",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v1_transportes_mdfe_nao_encerrados(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/transportes/mdfe/nao-encerrados` — Consulta os MDF-e não encerrados do emitente no autorizador (MDFeConsNaoEnc)"""
        return self._chamar(
            "GET",
            "/v1/transportes/mdfe/nao-encerrados",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe_por_chave_alteracao_pagamento(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe/{chave}/alteracao-pagamento` — Altera o pagamento do serviço de um MDF-e autorizado (evento 110118)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/mdfe/{_p(chave)}/alteracao-pagamento",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe_por_chave_cancelar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe/{chave}/cancelar` — Cancela um MDF-e autorizado (evento 110111)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/mdfe/{_p(chave)}/cancelar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe_por_chave_condutores(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe/{chave}/condutores` — Inclui condutor em um MDF-e autorizado (evento 110114)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/mdfe/{_p(chave)}/condutores",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe_por_chave_confirmacao_servico(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe/{chave}/confirmacao-servico` — Contratante confirma o serviço de um MDF-e recebido (evento 110117)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/mdfe/{_p(chave)}/confirmacao-servico",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe_por_chave_dfe(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe/{chave}/dfe` — Inclui DF-e em um MDF-e com carregamento posterior (evento 110115)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/mdfe/{_p(chave)}/dfe",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe_por_chave_encerrar(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe/{chave}/encerrar` — Encerra um MDF-e autorizado (evento 110112)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/mdfe/{_p(chave)}/encerrar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_transportes_mdfe_por_chave_pagamento_operacao(
        self,
        chave: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/transportes/mdfe/{chave}/pagamento-operacao` — Informa o pagamento da operação de um MDF-e autorizado (evento 110116)"""
        return self._chamar(
            "POST",
            f"/v1/transportes/mdfe/{_p(chave)}/pagamento-operacao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_transportes_status(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/transportes/status` — Consulta o status do serviço de CT-e ou MDF-e (não emite)"""
        return self._chamar(
            "GET",
            "/v1/transportes/status",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_tributario_calcular(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/tributario/calcular` — Calcula um tributo a partir de base e alíquota informadas"""
        return self._chamar(
            "POST",
            "/v1/tributario/calcular",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_tributario_codigos_por_grupo(
        self,
        grupo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tributario/codigos/{grupo}` — Lista os códigos fiscais oficiais de um grupo (ex.: ICMS40, PISNT, ICMSSN101)"""
        return self._chamar(
            "GET",
            f"/v1/tributario/codigos/{_p(grupo)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_tributario_devolucao_calcular(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/tributario/devolucao/calcular` — Tributos da devolução, total ou em partes, pelos valores da nota original"""
        return self._chamar(
            "POST",
            "/v1/tributario/devolucao/calcular",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_tributario_grupos(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/tributario/grupos` — Lista os grupos de código disponíveis para uma tag"""
        return self._chamar(
            "GET",
            "/v1/tributario/grupos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v1_tributario_regime_calcular(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/tributario/regime/calcular` — Tributos do item por regime (Presumido, Real, Simples e MEI), com memória, fundamento e fontes"""
        return self._chamar(
            "POST",
            "/v1/tributario/regime/calcular",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_tributario_simples_apuracao(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/tributario/simples/apuracao` — Apuração do Simples no mês: receita segregada, Fator R, sublimite, limite e valor por tributo"""
        return self._chamar(
            "POST",
            "/v1/tributario/simples/apuracao",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_tributario_simples_previa(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/tributario/simples/previa` — Prévia do Simples Nacional: valor do mês e partilha por tributo, com memória e fontes"""
        return self._chamar(
            "POST",
            "/v1/tributario/simples/previa",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_tributario_simular(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/tributario/simular` — Pré-visualiza o documento: valores e tributos por item, com memória, antes de emitir"""
        return self._chamar(
            "POST",
            "/v1/tributario/simular",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v1_tributario_venda_calcular(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v1/tributario/venda/calcular` — Tributos da venda inteira, prontos para o pedido /v2 da NF-e e da NFC-e"""
        return self._chamar(
            "POST",
            "/v1/tributario/venda/calcular",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v1_version(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v1/version` — Versão do serviço e do contrato"""
        return self._chamar(
            "GET",
            "/v1/version",
            cabecalhos=cabecalhos,
        )

    def post_v2_bpe_ta_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/bpe-ta/documentos` — Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210)"""
        return self._chamar(
            "POST",
            "/v2/bpe-ta/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_ta_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-ta/documentos/{referencia}` — Estado do BP-e com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/bpe-ta/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_ta_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-ta/documentos/{referencia}/eventos` — Linha do tempo de eventos do BP-e com prova"""
        return self._chamar(
            "GET",
            f"/v2/bpe-ta/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_bpe_ta_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/bpe-ta/documentos/{referencia}/eventos` — Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041)"""
        return self._chamar(
            "POST",
            f"/v2/bpe-ta/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_ta_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-ta/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoBPe, ONB-052)"""
        return self._chamar(
            "GET",
            f"/v2/bpe-ta/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_ta_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-ta/documentos/{referencia}/pdf` — DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)"""
        return self._chamar(
            "GET",
            f"/v2/bpe-ta/documentos/{_p(referencia)}/pdf",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_ta_documentos_por_referencia_protocolo(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-ta/documentos/{referencia}/protocolo` — protBPe: a prova de autorização do BP-e TA (o pacote oficial não traz XSD do processado)"""
        return self._chamar(
            "GET",
            f"/v2/bpe-ta/documentos/{_p(referencia)}/protocolo",
            cabecalhos=cabecalhos,
        )

    def post_v2_bpe_ta_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/bpe-ta/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/bpe-ta/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_ta_documentos_por_referencia_xml_assinado(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-ta/documentos/{referencia}/xml-assinado` — BPeTA assinado, como foi transmitido"""
        return self._chamar(
            "GET",
            f"/v2/bpe-ta/documentos/{_p(referencia)}/xml-assinado",
            cabecalhos=cabecalhos,
        )

    def post_v2_bpe_tm_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/bpe-tm/documentos` — Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210)"""
        return self._chamar(
            "POST",
            "/v2/bpe-tm/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_tm_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-tm/documentos/{referencia}` — Estado do BP-e com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/bpe-tm/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_tm_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-tm/documentos/{referencia}/eventos` — Linha do tempo de eventos do BP-e com prova"""
        return self._chamar(
            "GET",
            f"/v2/bpe-tm/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_bpe_tm_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/bpe-tm/documentos/{referencia}/eventos` — Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041)"""
        return self._chamar(
            "POST",
            f"/v2/bpe-tm/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_tm_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-tm/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoBPe, ONB-052)"""
        return self._chamar(
            "GET",
            f"/v2/bpe-tm/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_bpe_tm_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/bpe-tm/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/bpe-tm/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_tm_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe-tm/documentos/{referencia}/xml` — XML autorizado com o protocolo (bpeTMProc)"""
        return self._chamar(
            "GET",
            f"/v2/bpe-tm/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_bpe_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/bpe/documentos` — Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210)"""
        return self._chamar(
            "POST",
            "/v2/bpe/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe/documentos/{referencia}` — Estado do BP-e com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/bpe/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe/documentos/{referencia}/eventos` — Linha do tempo de eventos do BP-e com prova"""
        return self._chamar(
            "GET",
            f"/v2/bpe/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_bpe_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/bpe/documentos/{referencia}/eventos` — Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041)"""
        return self._chamar(
            "POST",
            f"/v2/bpe/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoBPe, ONB-052)"""
        return self._chamar(
            "GET",
            f"/v2/bpe/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe/documentos/{referencia}/pdf` — DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)"""
        return self._chamar(
            "GET",
            f"/v2/bpe/documentos/{_p(referencia)}/pdf",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_bpe_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/bpe/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/bpe/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_bpe_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/bpe/documentos/{referencia}/xml` — XML autorizado com o protocolo (bpeProc)"""
        return self._chamar(
            "GET",
            f"/v2/bpe/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_capacidades(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/capacidades` — O que cada modelo faz no contrato v2, por UF, município, ambiente e data"""
        return self._chamar(
            "GET",
            "/v2/capacidades",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_simplificado_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte-simplificado/documentos` — Emite CT-e Simplificado: numera, monta, assina, valida no XSD e transmite"""
        return self._chamar(
            "POST",
            "/v2/cte-simplificado/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_simplificado_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte-simplificado/documentos/{referencia}` — Estado do CT-e Simplificado com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/cte-simplificado/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_simplificado_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte-simplificado/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova"""
        return self._chamar(
            "GET",
            f"/v2/cte-simplificado/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_simplificado_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte-simplificado/documentos/{referencia}/eventos` — Pede um evento do CT-e Simplificado, com prova: cancelamento, carta_correcao, registro_multimodal, comprovante_entrega, cancelamento_comprovante, insucesso_entrega, cancelamento_insucesso"""
        return self._chamar(
            "POST",
            f"/v2/cte-simplificado/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_simplificado_documentos_por_referencia_eventos_por_idempotencia_reconsultar(
        self,
        referencia: str | int,
        idempotencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte-simplificado/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/cte-simplificado/documentos/{_p(referencia)}/eventos/{_p(idempotencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_simplificado_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte-simplificado/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoCTe)"""
        return self._chamar(
            "GET",
            f"/v2/cte-simplificado/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_simplificado_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte-simplificado/documentos/{referencia}/pdf` — Representação impressa do CT-e Simplificado; sem prova, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v2/cte-simplificado/documentos/{_p(referencia)}/pdf",
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_simplificado_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte-simplificado/documentos/{referencia}/reconsultar` — Consulta a autoridade pela chave do CT-e Simplificado e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/cte-simplificado/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_simplificado_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte-simplificado/documentos/{referencia}/xml` — XML autorizado com o protocolo (cteSimpProc); em contingência, o assinado"""
        return self._chamar(
            "GET",
            f"/v2/cte-simplificado/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_simplificado_previa(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte-simplificado/previa` — Papel de treino do CT-e Simplificado: o impresso do pedido, sem transmitir nem gravar"""
        return self._chamar(
            "POST",
            "/v2/cte-simplificado/previa",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte/documentos` — Emite CT-e: numera, monta, assina, valida no XSD e transmite"""
        return self._chamar(
            "POST",
            "/v2/cte/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte/documentos/{referencia}` — Estado do CT-e com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/cte/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova"""
        return self._chamar(
            "GET",
            f"/v2/cte/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte/documentos/{referencia}/eventos` — Pede um evento do CT-e, com prova: cancelamento, carta_correcao, registro_multimodal, comprovante_entrega, cancelamento_comprovante, insucesso_entrega, cancelamento_insucesso"""
        return self._chamar(
            "POST",
            f"/v2/cte/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_documentos_por_referencia_eventos_por_idempotencia_reconsultar(
        self,
        referencia: str | int,
        idempotencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/cte/documentos/{_p(referencia)}/eventos/{_p(idempotencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoCTe)"""
        return self._chamar(
            "GET",
            f"/v2/cte/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte/documentos/{referencia}/pdf` — Representação impressa do CT-e; sem prova, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v2/cte/documentos/{_p(referencia)}/pdf",
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte/documentos/{referencia}/reconsultar` — Consulta a autoridade pela chave do CT-e e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/cte/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_cte_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cte/documentos/{referencia}/xml` — XML autorizado com o protocolo (cteProc); em contingência, o assinado"""
        return self._chamar(
            "GET",
            f"/v2/cte/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_cte_previa(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cte/previa` — Papel de treino do CT-e: o impresso do pedido, sem transmitir nem gravar"""
        return self._chamar(
            "POST",
            "/v2/cte/previa",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_cteos_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cteos/documentos` — Emite CT-e OS: numera, monta, assina, valida no XSD e transmite"""
        return self._chamar(
            "POST",
            "/v2/cteos/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_cteos_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cteos/documentos/{referencia}` — Estado do CT-e OS com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/cteos/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_cteos_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cteos/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova"""
        return self._chamar(
            "GET",
            f"/v2/cteos/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_cteos_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cteos/documentos/{referencia}/eventos` — Pede um evento do CT-e OS, com prova: cancelamento, carta_correcao, gtv"""
        return self._chamar(
            "POST",
            f"/v2/cteos/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_cteos_documentos_por_referencia_eventos_por_idempotencia_reconsultar(
        self,
        referencia: str | int,
        idempotencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cteos/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/cteos/documentos/{_p(referencia)}/eventos/{_p(idempotencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_cteos_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cteos/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoCTe)"""
        return self._chamar(
            "GET",
            f"/v2/cteos/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_cteos_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cteos/documentos/{referencia}/pdf` — Representação impressa do CT-e OS; sem prova, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v2/cteos/documentos/{_p(referencia)}/pdf",
            cabecalhos=cabecalhos,
        )

    def post_v2_cteos_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cteos/documentos/{referencia}/reconsultar` — Consulta a autoridade pela chave do CT-e OS e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/cteos/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_cteos_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/cteos/documentos/{referencia}/xml` — XML autorizado com o protocolo (cteOSProc); em contingência, o assinado"""
        return self._chamar(
            "GET",
            f"/v2/cteos/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_cteos_previa(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/cteos/previa` — Papel de treino do CT-e OS: o impresso do pedido, sem transmitir nem gravar"""
        return self._chamar(
            "POST",
            "/v2/cteos/previa",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_dce_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/dce/documentos` — Emite a DC-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-180)"""
        return self._chamar(
            "POST",
            "/v2/dce/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_dce_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/dce/documentos/{referencia}` — Estado da DC-e com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/dce/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_dce_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/dce/documentos/{referencia}/eventos` — Linha do tempo de eventos da DC-e com prova"""
        return self._chamar(
            "GET",
            f"/v2/dce/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_dce_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/dce/documentos/{referencia}/eventos` — Cancela a DC-e (110111) com prova; idempotente por `idempotencia` (ONB-040/041)"""
        return self._chamar(
            "POST",
            f"/v2/dce/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_dce_documentos_por_referencia_eventos_por_idempotencia_reconsultar(
        self,
        referencia: str | int,
        idempotencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/dce/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/dce/documentos/{_p(referencia)}/eventos/{_p(idempotencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_dce_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoDCe, ONB-052)"""
        return self._chamar(
            "GET",
            f"/v2/dce/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_dce_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/dce/documentos/{referencia}/pdf` — DACE gerada do XML; sem prova, com a marca de sem valor fiscal (ONB-051)"""
        return self._chamar(
            "GET",
            f"/v2/dce/documentos/{_p(referencia)}/pdf",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_dce_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/dce/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/dce/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_dce_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/dce/documentos/{referencia}/xml` — XML autorizado com o protocolo (dceProc); em contingência, o assinado"""
        return self._chamar(
            "GET",
            f"/v2/dce/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_mdfe_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/mdfe/documentos` — Emite MDF-e: numera, monta, assina, valida no XSD e transmite"""
        return self._chamar(
            "POST",
            "/v2/mdfe/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_mdfe_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/mdfe/documentos/{referencia}` — Estado do MDF-e com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/mdfe/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_mdfe_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/mdfe/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova"""
        return self._chamar(
            "GET",
            f"/v2/mdfe/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_mdfe_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/mdfe/documentos/{referencia}/eventos` — Pede um evento do MDF-e, com prova: cancelamento, encerramento, inclusao_condutor, inclusao_dfe, pagamento_operacao, alteracao_pagamento"""
        return self._chamar(
            "POST",
            f"/v2/mdfe/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_mdfe_documentos_por_referencia_eventos_por_idempotencia_reconsultar(
        self,
        referencia: str | int,
        idempotencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/mdfe/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/mdfe/documentos/{_p(referencia)}/eventos/{_p(idempotencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_mdfe_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/mdfe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoMDFe)"""
        return self._chamar(
            "GET",
            f"/v2/mdfe/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_mdfe_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/mdfe/documentos/{referencia}/pdf` — Representação impressa do MDF-e; sem prova, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v2/mdfe/documentos/{_p(referencia)}/pdf",
            cabecalhos=cabecalhos,
        )

    def post_v2_mdfe_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/mdfe/documentos/{referencia}/reconsultar` — Consulta a autoridade pela chave do MDF-e e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/mdfe/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_mdfe_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/mdfe/documentos/{referencia}/xml` — XML autorizado com o protocolo (mdfeProc); em contingência, o assinado"""
        return self._chamar(
            "GET",
            f"/v2/mdfe/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_mdfe_nao_encerrados(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/mdfe/nao-encerrados` — MDF-e não encerrados do emitente, perguntados ao autorizador (só leitura)"""
        return self._chamar(
            "GET",
            "/v2/mdfe/nao-encerrados",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_mdfe_previa(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/mdfe/previa` — Papel de treino do MDF-e: o impresso do pedido, sem transmitir nem gravar"""
        return self._chamar(
            "POST",
            "/v2/mdfe/previa",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_nf3e_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nf3e/documentos` — Emite a NF3e: confere, monta, assina, valida no XSD e transmite"""
        return self._chamar(
            "POST",
            "/v2/nf3e/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_nf3e_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nf3e/documentos/{referencia}` — Estado da NF3e com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/nf3e/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_nf3e_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nf3e/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova"""
        return self._chamar(
            "GET",
            f"/v2/nf3e/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_nf3e_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nf3e/documentos/{referencia}/eventos` — Pede o cancelamento (110111) da NF3e, com prova"""
        return self._chamar(
            "POST",
            f"/v2/nf3e/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_nf3e_documentos_por_referencia_eventos_por_idempotencia_reconsultar(
        self,
        referencia: str | int,
        idempotencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/nf3e/documentos/{_p(referencia)}/eventos/{_p(idempotencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_nf3e_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nf3e/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNF3e)"""
        return self._chamar(
            "GET",
            f"/v2/nf3e/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_nf3e_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nf3e/documentos/{referencia}/pdf` — DANF3E gerado do XML; sem prova, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v2/nf3e/documentos/{_p(referencia)}/pdf",
            cabecalhos=cabecalhos,
        )

    def post_v2_nf3e_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nf3e/documentos/{referencia}/reconsultar` — Consulta a autoridade (NF3eConsulta) e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/nf3e/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_nf3e_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nf3e/documentos/{referencia}/xml` — XML autorizado com o protocolo (nf3eProc)"""
        return self._chamar(
            "GET",
            f"/v2/nf3e/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfag_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfag/documentos` — Emite a NFAg: confere, numera, monta, assina, valida no XSD e transmite (ONB-210)"""
        return self._chamar(
            "POST",
            "/v2/nfag/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfag_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfag/documentos/{referencia}` — Estado da NFAg com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/nfag/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfag_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfag/documentos/{referencia}/eventos` — Linha do tempo de eventos da NFAg com prova"""
        return self._chamar(
            "GET",
            f"/v2/nfag/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfag_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfag/documentos/{referencia}/eventos` — Eventos do emitente da NFAg com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041)"""
        return self._chamar(
            "POST",
            f"/v2/nfag/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfag_documentos_por_referencia_eventos_fisco(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfag/documentos/{referencia}/eventos-fisco` — Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFAg §3.6.2)"""
        return self._chamar(
            "GET",
            f"/v2/nfag/documentos/{_p(referencia)}/eventos-fisco",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfag_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfag/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFAg, ONB-052)"""
        return self._chamar(
            "GET",
            f"/v2/nfag/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfag_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfag/documentos/{referencia}/pdf` — DANFAG gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)"""
        return self._chamar(
            "GET",
            f"/v2/nfag/documentos/{_p(referencia)}/pdf",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_nfag_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfag/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/nfag/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfag_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfag/documentos/{referencia}/xml` — XML autorizado com o protocolo (nfagProc); em contingência, o assinado"""
        return self._chamar(
            "GET",
            f"/v2/nfag/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfag_status_servico(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfag/status-servico` — Status do serviço de autorização da NFAg na UF (NFAgStatusServico); simulação responde 107"""
        return self._chamar(
            "GET",
            "/v2/nfag/status-servico",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfce_credenciais_csc(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfce/credenciais/csc` — CSC configurados da NFC-e: só metadados (existe, idToken, datas)"""
        return self._chamar(
            "GET",
            "/v2/nfce/credenciais/csc",
            cabecalhos=cabecalhos,
        )

    def put_v2_nfce_credenciais_csc(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v2/nfce/credenciais/csc` — Grava (ou troca) o CSC e o idToken da NFC-e de uma UF e ambiente; o CSC nunca volta"""
        return self._chamar(
            "PUT",
            "/v2/nfce/credenciais/csc",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_nfcom_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfcom/documentos` — Emite a NFCom: confere, numera, monta, assina, valida no XSD e transmite (ONB-190)"""
        return self._chamar(
            "POST",
            "/v2/nfcom/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfcom_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfcom/documentos/{referencia}` — Estado da NFCom com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/nfcom/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfcom_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfcom/documentos/{referencia}/eventos` — Linha do tempo de eventos da NFCom com prova"""
        return self._chamar(
            "GET",
            f"/v2/nfcom/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfcom_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfcom/documentos/{referencia}/eventos` — Eventos do emitente da NFCom com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041)"""
        return self._chamar(
            "POST",
            f"/v2/nfcom/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfcom_documentos_por_referencia_eventos_fisco(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfcom/documentos/{referencia}/eventos-fisco` — Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFCom §3.6.2)"""
        return self._chamar(
            "GET",
            f"/v2/nfcom/documentos/{_p(referencia)}/eventos-fisco",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfcom_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfcom/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFCom, ONB-052)"""
        return self._chamar(
            "GET",
            f"/v2/nfcom/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfcom_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfcom/documentos/{referencia}/pdf` — DANFE-COM gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)"""
        return self._chamar(
            "GET",
            f"/v2/nfcom/documentos/{_p(referencia)}/pdf",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_nfcom_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfcom/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/nfcom/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfcom_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfcom/documentos/{referencia}/xml` — XML autorizado com o protocolo (nfcomProc); em contingência, o assinado"""
        return self._chamar(
            "GET",
            f"/v2/nfcom/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfcom_status_servico(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfcom/status-servico` — Status do serviço de autorização da NFCom na UF (NFComStatusServico); simulação responde 107"""
        return self._chamar(
            "GET",
            "/v2/nfcom/status-servico",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_nfgas_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfgas/documentos` — Emite a NFGás: confere, numera, monta, assina, valida no XSD e transmite (ONB-200)"""
        return self._chamar(
            "POST",
            "/v2/nfgas/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfgas_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfgas/documentos/{referencia}` — Estado da NFGás com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/nfgas/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfgas_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfgas/documentos/{referencia}/eventos` — Linha do tempo de eventos da NFGás com prova"""
        return self._chamar(
            "GET",
            f"/v2/nfgas/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfgas_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfgas/documentos/{referencia}/eventos` — Eventos do emitente da NFGás com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041)"""
        return self._chamar(
            "POST",
            f"/v2/nfgas/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfgas_documentos_por_referencia_eventos_fisco(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfgas/documentos/{referencia}/eventos-fisco` — Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFGás §3.6.2)"""
        return self._chamar(
            "GET",
            f"/v2/nfgas/documentos/{_p(referencia)}/eventos-fisco",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfgas_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFGas, ONB-052)"""
        return self._chamar(
            "GET",
            f"/v2/nfgas/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfgas_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfgas/documentos/{referencia}/pdf` — DANFGas gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)"""
        return self._chamar(
            "GET",
            f"/v2/nfgas/documentos/{_p(referencia)}/pdf",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_nfgas_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfgas/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/nfgas/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfgas_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfgas/documentos/{referencia}/xml` — XML autorizado com o protocolo (nfgasProc); em contingência, o assinado"""
        return self._chamar(
            "GET",
            f"/v2/nfgas/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfgas_status_servico(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfgas/status-servico` — Status do serviço de autorização da NFGás na UF (NFGasStatusServico); simulação responde 107"""
        return self._chamar(
            "GET",
            "/v2/nfgas/status-servico",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_municipal_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-municipal/documentos` — Emite a NFS-e municipal (ABRASF 2.04, GerarNfse): numera o RPS, assina, valida no XSD e transmite"""
        return self._chamar(
            "POST",
            "/v2/nfse-municipal/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_municipal_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-municipal/documentos/{referencia}` — Estado da NFS-e municipal com prova, sem ir à prefeitura"""
        return self._chamar(
            "GET",
            f"/v2/nfse-municipal/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_municipal_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-municipal/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova"""
        return self._chamar(
            "GET",
            f"/v2/nfse-municipal/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_municipal_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-municipal/documentos/{referencia}/eventos` — Cancela a NFS-e municipal (CancelarNfse), com prova"""
        return self._chamar(
            "POST",
            f"/v2/nfse-municipal/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_municipal_documentos_por_referencia_eventos_por_idempotencia_reconsultar(
        self,
        referencia: str | int,
        idempotencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-municipal/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Pergunta ao município se a NFS-e está cancelada e grava o veredito (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/nfse-municipal/documentos/{_p(referencia)}/eventos/{_p(idempotencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_municipal_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-municipal/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do retorno do cancelamento, como o município o devolveu"""
        return self._chamar(
            "GET",
            f"/v2/nfse-municipal/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_municipal_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-municipal/documentos/{referencia}/pdf` — Recusado: o padrão ABRASF 2.04 não define a representação impressa da NFS-e"""
        return self._chamar(
            "GET",
            f"/v2/nfse-municipal/documentos/{_p(referencia)}/pdf",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_municipal_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-municipal/documentos/{referencia}/reconsultar` — Pergunta ao município pelo RPS e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/nfse-municipal/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_municipal_documentos_por_referencia_substituicao(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-municipal/documentos/{referencia}/substituicao` — Substitui a NFS-e autorizada por outra (SubstituirNfse): cancela a antiga e gera a nova"""
        return self._chamar(
            "POST",
            f"/v2/nfse-municipal/documentos/{_p(referencia)}/substituicao",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_municipal_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-municipal/documentos/{referencia}/xml` — XML da NFS-e municipal autorizada (CompNfse)"""
        return self._chamar(
            "GET",
            f"/v2/nfse-municipal/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_municipal_lotes(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-municipal/lotes` — Envia um lote de RPS (RecepcionarLoteRps); cada item é um documento com a referência dele"""
        return self._chamar(
            "POST",
            "/v2/nfse-municipal/lotes",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_municipal_lotes_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-municipal/lotes/{referencia}` — Situação do lote e de cada documento, sem ir à prefeitura"""
        return self._chamar(
            "GET",
            f"/v2/nfse-municipal/lotes/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_municipal_lotes_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-municipal/lotes/{referencia}/reconsultar` — Pergunta ao município pelo lote (ConsultarLoteRps) e grava o desfecho de cada documento"""
        return self._chamar(
            "POST",
            f"/v2/nfse-municipal/lotes/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_municipal_series_por_serie(
        self,
        serie: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-municipal/series/{serie}` — Próximo número, último autorizado e lacunas da série do RPS"""
        return self._chamar(
            "GET",
            f"/v2/nfse-municipal/series/{_p(serie)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_nacional_documentos(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-nacional/documentos` — Emite a NFS-e nacional: numera a DPS, monta, assina, valida no XSD e transmite à SEFIN"""
        return self._chamar(
            "POST",
            "/v2/nfse-nacional/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_nacional_documentos_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-nacional/documentos/{referencia}` — Estado da NFS-e com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/nfse-nacional/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_nacional_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-nacional/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova"""
        return self._chamar(
            "GET",
            f"/v2/nfse-nacional/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_nacional_documentos_por_referencia_eventos(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-nacional/documentos/{referencia}/eventos` — Pede um evento da NFS-e, com prova: cancelamento, confirmação ou rejeição do prestador"""
        return self._chamar(
            "POST",
            f"/v2/nfse-nacional/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_nacional_documentos_por_referencia_eventos_por_idempotencia_reconsultar(
        self,
        referencia: str | int,
        idempotencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-nacional/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Pergunta à SEFIN por um evento incerto e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/nfse-nacional/documentos/{_p(referencia)}/eventos/{_p(idempotencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_nacional_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-nacional/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento da NFS-e como a SEFIN o devolveu"""
        return self._chamar(
            "GET",
            f"/v2/nfse-nacional/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_nacional_documentos_por_referencia_pdf(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-nacional/documentos/{referencia}/pdf` — DANFSe gerado do XML autorizado"""
        return self._chamar(
            "GET",
            f"/v2/nfse-nacional/documentos/{_p(referencia)}/pdf",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_nacional_documentos_por_referencia_reconsultar(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-nacional/documentos/{referencia}/reconsultar` — Pergunta à SEFIN pela DPS e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/nfse-nacional/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_nacional_documentos_por_referencia_substituicao(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-nacional/documentos/{referencia}/substituicao` — Substitui a NFS-e autorizada por uma nova, com referência própria (DPS com `subst`)"""
        return self._chamar(
            "POST",
            f"/v2/nfse-nacional/documentos/{_p(referencia)}/substituicao",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_nacional_documentos_por_referencia_xml(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-nacional/documentos/{referencia}/xml` — XML da NFS-e autorizada"""
        return self._chamar(
            "GET",
            f"/v2/nfse-nacional/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_nfse_nacional_previa(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/nfse-nacional/previa` — Papel de treino: o DANFSe do pedido, sem transmitir nem gravar"""
        return self._chamar(
            "POST",
            "/v2/nfse-nacional/previa",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_nfse_nacional_series_por_serie(
        self,
        serie: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/nfse-nacional/series/{serie}` — Próximo número, último autorizado e lacunas da série da DPS"""
        return self._chamar(
            "GET",
            f"/v2/nfse-nacional/series/{_p(serie)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_pendentes(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/pendentes` — O que o motor ainda não fechou: documentos v2 pendentes, em processamento ou incertos, e a contingência"""
        return self._chamar(
            "GET",
            "/v2/pendentes",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_preflight(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/preflight` — O que falta para emitir: certificado, CSC, credenciamento, cadastro municipal, série, ambiente"""
        return self._chamar(
            "GET",
            "/v2/preflight",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_recebidos(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/recebidos` — Documentos recebidos, um por chave, em ordem de NSU, com cursor, filtros e lacunas"""
        return self._chamar(
            "GET",
            "/v2/recebidos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_recebidos_configurar(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/recebidos/configurar` — Informa o último NSU que o interessado já recebeu em outro sistema"""
        return self._chamar(
            "POST",
            "/v2/recebidos/configurar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_recebidos_controle(
        self,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/recebidos/controle` — Último NSU, maior NSU, lacunas e espera da distribuição, por interessado e ambiente"""
        return self._chamar(
            "GET",
            "/v2/recebidos/controle",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_recebidos_sincronizar(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/recebidos/sincronizar` — Busca um lote na distribuição DF-e (distNSU contínuo ou consNSU de lacuna) e grava o que veio"""
        return self._chamar(
            "POST",
            "/v2/recebidos/sincronizar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_recebidos_por_chave(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/recebidos/{chave}` — Detalhe estruturado do documento recebido, com os eventos distribuídos para a chave"""
        return self._chamar(
            "GET",
            f"/v2/recebidos/{_p(chave)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_recebidos_por_chave_eventos(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/recebidos/{chave}/eventos` — Eventos que o tenant registrou sobre o documento recebido (manifestação, ator interessado, desacordo), com prova"""
        return self._chamar(
            "GET",
            f"/v2/recebidos/{_p(chave)}/eventos",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_recebidos_por_chave_eventos(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/recebidos/{chave}/eventos` — Evento de quem recebeu o documento, com prova: desacordo (610110) e cancelamento do desacordo (610111) do tomador do CT-e; ator interessado (110150) do destinatário ou do transportador da NF-e"""
        return self._chamar(
            "POST",
            f"/v2/recebidos/{_p(chave)}/eventos",
            consulta=consulta,
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_recebidos_por_chave_eventos_por_idempotencia_reconsultar(
        self,
        chave: str | int,
        idempotencia: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar` — Consulta no autorizador o desfecho do evento de quem recebeu o documento e grava a prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/recebidos/{_p(chave)}/eventos/{_p(idempotencia)}/reconsultar",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_recebidos_por_chave_eventos_por_tipo_por_sequencia_xml(
        self,
        chave: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFe ou procEventoCTe), com ETag e X-Sha256"""
        return self._chamar(
            "GET",
            f"/v2/recebidos/{_p(chave)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_recebidos_por_chave_manifestacao(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/recebidos/{chave}/manifestacao` — Manifestação do destinatário sobre a NF-e recebida (ciência, confirmação, desconhecimento, não realizada)"""
        return self._chamar(
            "POST",
            f"/v2/recebidos/{_p(chave)}/manifestacao",
            consulta=consulta,
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_recebidos_por_chave_pdf(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/recebidos/{chave}/pdf` — DANFE, DAMDFE, DACTE ou DACTE OS do documento recebido, gerado do XML completo; só resumo é 409 (nunca PDF em branco)"""
        return self._chamar(
            "GET",
            f"/v2/recebidos/{_p(chave)}/pdf",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_recebidos_por_chave_xml(
        self,
        chave: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/recebidos/{chave}/xml` — XML completo (nfeProc, mdfeProc, cteProc, cteSimpProc, cteOSProc) recebido, com ETag e X-Sha256; só resumo é 409"""
        return self._chamar(
            "GET",
            f"/v2/recebidos/{_p(chave)}/xml",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_transportador_credenciais(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/transportador/credenciais` — RNTRC, TAF e registro estadual configurados por CNPJ: só metadados"""
        return self._chamar(
            "GET",
            "/v2/transportador/credenciais",
            cabecalhos=cabecalhos,
        )

    def put_v2_transportador_credenciais(
        self,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`PUT /v2/transportador/credenciais` — Grava (ou troca) o RNTRC, o TAF ou o registro estadual de um CNPJ; o número nunca volta"""
        return self._chamar(
            "PUT",
            "/v2/transportador/credenciais",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_vendas(
        self,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/vendas` — Registra a venda/pedido; a regra da empresa decide NF-e, NFC-e ou NFS-e e quando emitir"""
        return self._chamar(
            "POST",
            "/v2/vendas",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_vendas_por_referencia(
        self,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/vendas/{referencia}` — A venda, a regra que decidiu e o estado do documento"""
        return self._chamar(
            "GET",
            f"/v2/vendas/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def post_v2_vendas_por_referencia_pagamento_confirmado(
        self,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/vendas/{referencia}/pagamento-confirmado` — Gatilho: pagamento confirmado → emitir pela regra da empresa (idempotente)"""
        return self._chamar(
            "POST",
            f"/v2/vendas/{_p(referencia)}/pagamento-confirmado",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_version(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/version` — Versão da API e do contrato"""
        return self._chamar(
            "GET",
            "/v2/version",
            cabecalhos=cabecalhos,
        )

    def post_v2_webhooks_entregas_por_entrega_id_reprocessar(
        self,
        entrega_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/webhooks/entregas/{entrega_id}/reprocessar` — Recoloca na fila uma entrega de webhook que falhou (mesma entrega, sem duplicar aviso)"""
        return self._chamar(
            "POST",
            f"/v2/webhooks/entregas/{_p(entrega_id)}/reprocessar",
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_contingencia(
        self,
        modelo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/contingencia` — Modalidades de contingência do modelo e o que o motor faz em cada uma"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/contingencia",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_documentos(
        self,
        modelo: str | int,
        *,
        corpo: Any = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/documentos` — Emite o documento: valida, monta, assina, valida no XSD e transmite"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/documentos",
            corpo=corpo,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_documentos_por_referencia(
        self,
        modelo: str | int,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/documentos/{referencia}` — Estado do documento com prova, sem ir à autoridade"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/documentos/{_p(referencia)}",
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_documentos_por_referencia_eventos(
        self,
        modelo: str | int,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/documentos/{_p(referencia)}/eventos",
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_documentos_por_referencia_eventos(
        self,
        modelo: str | int,
        referencia: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/documentos/{referencia}/eventos` — Pede um evento (cancelamento, cancelamento por substituição, carta de correção, conciliação financeira, insucesso na entrega, ator interessado, comprovante de entrega, prorrogação da suspensão do ICMS, vinculação de pagamento e o cancelamento dela) com prova"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/documentos/{_p(referencia)}/eventos",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_documentos_por_referencia_eventos_por_idempotencia_reconsultar(
        self,
        modelo: str | int,
        referencia: str | int,
        idempotencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/documentos/{_p(referencia)}/eventos/{_p(idempotencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_documentos_por_referencia_eventos_por_tipo_por_sequencia_xml(
        self,
        modelo: str | int,
        referencia: str | int,
        tipo: str | int,
        sequencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFe)"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/documentos/{_p(referencia)}/eventos/{_p(tipo)}/{_p(sequencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_documentos_por_referencia_pdf(
        self,
        modelo: str | int,
        referencia: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/documentos/{referencia}/pdf` — Representação impressa (DANFE/DANFCe) gerada do XML; sem prova, com a marca de sem valor fiscal"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/documentos/{_p(referencia)}/pdf",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_documentos_por_referencia_reconsultar(
        self,
        modelo: str | int,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia)"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/documentos/{_p(referencia)}/reconsultar",
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_documentos_por_referencia_regularizar(
        self,
        modelo: str | int,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/documentos/{referencia}/regularizar` — Regulariza agora o documento emitido em contingência, com a mesma chave (o worker faz o mesmo sozinho)"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/documentos/{_p(referencia)}/regularizar",
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_documentos_por_referencia_xml(
        self,
        modelo: str | int,
        referencia: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/documentos/{referencia}/xml` — XML autorizado com o protocolo (nfeProc); em contingência, o assinado"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/documentos/{_p(referencia)}/xml",
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_importacoes(
        self,
        modelo: str | int,
        *,
        formulario: Mapping[str, CampoFormulario] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/importacoes` — Envia o CSV ou TXT e devolve a prévia por linha; nada é emitido"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/importacoes",
            formulario=formulario,
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_importacoes_por_importacao_id(
        self,
        modelo: str | int,
        importacao_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/importacoes/{importacao_id}` — Progresso da importação: linhas por situação e documentos por estado"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/importacoes/{_p(importacao_id)}",
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_importacoes_por_importacao_id_cancelar(
        self,
        modelo: str | int,
        importacao_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/importacoes/{importacao_id}/cancelar` — Cancela as linhas ainda não enviadas, ou descarta a prévia"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/importacoes/{_p(importacao_id)}/cancelar",
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_importacoes_por_importacao_id_confirmar(
        self,
        modelo: str | int,
        importacao_id: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/importacoes/{importacao_id}/confirmar` — Confirma a prévia, uma vez só: as linhas válidas vão para a fila do worker"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/importacoes/{_p(importacao_id)}/confirmar",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_importacoes_por_importacao_id_linhas(
        self,
        modelo: str | int,
        importacao_id: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/importacoes/{importacao_id}/linhas` — Resultado por linha: situação, motivo e documento"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/importacoes/{_p(importacao_id)}/linhas",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_importacoes_por_importacao_id_recusadas(
        self,
        modelo: str | int,
        importacao_id: str | int,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/importacoes/{importacao_id}/recusadas` — CSV das linhas sem nota, com o motivo, pronto para corrigir e reenviar"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/importacoes/{_p(importacao_id)}/recusadas",
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_inutilizacoes(
        self,
        modelo: str | int,
        *,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/inutilizacoes` — Inutiliza uma faixa de numeração, idempotente por referência, com prova"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/inutilizacoes",
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def post_v2_por_modelo_previa(
        self,
        modelo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        corpo: Any = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`POST /v2/{modelo}/previa` — Papel de treino: o DANFE ou o cupom do pedido, sem transmitir nem gravar"""
        return self._chamar(
            "POST",
            f"/v2/{_p(modelo)}/previa",
            consulta=consulta,
            corpo=corpo,
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_series_por_serie(
        self,
        modelo: str | int,
        serie: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/series/{serie}` — Próximo número, último autorizado e lacunas conhecidas da série"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/series/{_p(serie)}",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_v2_por_modelo_status_servico(
        self,
        modelo: str | int,
        *,
        consulta: Mapping[str, Any] | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /v2/{modelo}/status-servico` — Status do autorizador da UF (consStatServ); nunca emite"""
        return self._chamar(
            "GET",
            f"/v2/{_p(modelo)}/status-servico",
            consulta=consulta,
            cabecalhos=cabecalhos,
        )

    def get_version(
        self,
        *,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """`GET /version` — Versão do serviço e do contrato"""
        return self._chamar(
            "GET",
            "/version",
            cabecalhos=cabecalhos,
        )
