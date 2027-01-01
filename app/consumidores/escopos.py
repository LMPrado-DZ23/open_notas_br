"""Escopos fechados: da credencial de consumidor e da credencial de vínculo.

Credencial de **consumidor** (`nbc_`), exigida rota a rota (não por método HTTP, ao contrário da chave de tenant):

- `leitura` — consultar o próprio consumidor, os tenants que alcança, a hierarquia, vínculos, uso e auditoria;
- `tenants` — criar tenant próprio e a hierarquia dele (empresa, estabelecimento);
- `vinculos` — emitir a credencial de um vínculo que um tenant autorizou;
- `credenciais` — emitir e revogar credenciais do próprio consumidor;
- `chaves` — criar, listar e revogar chaves das empresas de que o consumidor é dono, e trocar a principal. Só entra quando
  pedido: a credencial que já existia não ganha esse poder, nem a que só cria empresas;
- `webhooks` — configurar o webhook do próprio consumidor e rotacionar o segredo dele (2ª fatia). Ler a
  configuração e as entregas é `leitura`.

Chave **adicional da empresa** (`nb_`): os escopos operacionais e, só quando pedidos, `webhook` e `cadastro_fiscal`, que
abrem as rotas de `app.api.deps.ESCOPOS_DE_ADMINISTRACAO`. `producao` também fica de fora.

Credencial de **vínculo** (`nb_`, chave de tenant): só os escopos operacionais da chave de tenant. `producao` fica
de fora de propósito — produção é habilitação do dono do tenant, não algo que ele delega a outro produto.

`exportacao` (ADR 0025) só existe no **acesso delegado** (vínculo com `delegacao`, o "módulo do contador"): pedir e
cancelar exportação de XML em lote. O acesso delegado só aceita `leitura` e `exportacao` (`ESCOPOS_DELEGADOS`), e o
banco recusa outro escopo nele (`ck_vinculos_consumidor_delegacao_somente_leitura`).
"""

from __future__ import annotations

from typing import Literal

EscopoConsumidor = Literal["leitura", "tenants", "vinculos", "credenciais", "webhooks", "chaves"]
#: O que recebe quem não pede escopos ao criar o consumidor. Lista fechada: escopo novo só entra quando pedido.
ESCOPOS_CONSUMIDOR_PADRAO: tuple[EscopoConsumidor, ...] = (
    "leitura",
    "tenants",
    "vinculos",
    "credenciais",
    "webhooks",
)

#: O que a chave de serviço (`nbs_`) pode dar a um consumidor. O padrão dela é a mesma lista sem `chaves`. Escopo novo de consumidor
#: não entra sozinho: `certificados` entra aqui, só no primeiro, quando existir.
ESCOPOS_QUE_O_SERVICO_DA: tuple[EscopoConsumidor, ...] = (
    "leitura",
    "tenants",
    "vinculos",
    "credenciais",
    "chaves",
)
ESCOPOS_DO_SERVICO_PADRAO: tuple[EscopoConsumidor, ...] = (
    "leitura",
    "tenants",
    "vinculos",
    "credenciais",
)

EscopoDaEmpresa = Literal["leitura", "emissao", "eventos", "recebidos"]
#: O que a chave da empresa criada pelo consumidor recebe sem pedido: opera documentos, sem `producao`.
ESCOPOS_DA_EMPRESA: tuple[EscopoDaEmpresa, ...] = ("leitura", "emissao", "eventos", "recebidos")
EscopoDeChaveAdicional = Literal[
    "leitura", "emissao", "eventos", "recebidos", "webhook", "cadastro_fiscal"
]

EscopoVinculo = Literal["leitura", "emissao", "eventos", "recebidos", "exportacao"]
ESCOPOS_VINCULO: tuple[EscopoVinculo, ...] = (
    "leitura",
    "emissao",
    "eventos",
    "recebidos",
    "exportacao",
)
#: Os únicos escopos do acesso delegado: ler e exportar. Nada que emita, cancele ou transmita.
ESCOPOS_DELEGADOS: frozenset[str] = frozenset({"leitura", "exportacao"})

__all__ = [
    "ESCOPOS_CONSUMIDOR_PADRAO",
    "ESCOPOS_DA_EMPRESA",
    "ESCOPOS_DELEGADOS",
    "ESCOPOS_DO_SERVICO_PADRAO",
    "ESCOPOS_QUE_O_SERVICO_DA",
    "ESCOPOS_VINCULO",
    "EscopoConsumidor",
    "EscopoDaEmpresa",
    "EscopoDeChaveAdicional",
    "EscopoVinculo",
]
