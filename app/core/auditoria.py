"""Trilha de auditoria append-only (C1), encadeada por HMAC (ADR 0041).

A tabela `auditoria_eventos` guarda **o que aconteceu**, não o que a aplicação gostaria que tivesse
acontecido. O banco recusa `UPDATE` e `DELETE` por trigger; este módulo só escreve. Cada evento leva o elo da cadeia
do tenant (`auditoria_cadeia.encadear`): apagar, alterar, inserir no meio ou reordenar aparece na verificação.

Regras de conteúdo, porque auditoria que vaza é segundo incidente:

- `detalhe` recebe **apenas** campos de uma lista fechada (`CHAVES_PERMITIDAS`). Chave de acesso, código de
  status, UF, série e número são identificadores fiscais públicos; certificado, senha, CSC, token e
  payload de cliente não entram — nem por engano, nem "temporariamente para depurar".
- a chave de idempotência (`detalhe.idempotency_key`) é texto livre do chamador e pode trazer nome ou CPF: entra só o
  resumo com segredo (`auditoria_cadeia.resumo_do_chamador`), que ainda correlaciona os eventos do mesmo pedido.
- `ator` é a identificação da credencial (prefixo da API key), nunca a chave inteira: quem lê a auditoria
  não deve poder autenticar com ela.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores import contexto as contexto_consumidor
from app.core import auditoria_cadeia
from app.db.models.auditoria import AuditoriaEvento
from app.db.trilha import transacao_da_trilha

#: Campos aceitos em `detalhe`. Qualquer outro é descartado — a lista é a defesa, não o chamador.
CHAVES_PERMITIDAS = frozenset(
    {
        "chave",
        "cstat",
        "uf",
        "ambiente",
        "serie",
        "numero",
        "protocolo",
        "recibo",
        "motivo",
        "idempotency_key",
        "modelo",
        # Sequência do evento fiscal (nSeqEvento): identificador público, como série e número. Sem ela a
        # trilha não distingue a primeira CC-e da terceira.
        "sequencia",
        # Código oficial do evento (110111, 110110, 110001...) e o desfecho booleano. São identificadores
        # públicos do leiaute, não dado de cliente: a trilha precisa deles para dizer QUAL evento foi registrado.
        "tipo_evento",
        "aceito",
        # Alíquota de IBS/CBS informada pelo contribuinte: ano e frações são parâmetros fiscais, não dado de
        # cliente. O texto livre de `fonte_ato` fica fora: vai na tabela e no payload da apuração que o usou.
        "ano",
        "aliquota_cbs",
        "aliquota_ibs",
        # Ajuste de plataforma do consumidor (ADR 0015, 2ª fatia): situação e cota antes e depois. São parâmetros da
        # conta definidos pela plataforma, não dado de cliente.
        "status_anterior",
        "status_novo",
        "limite_anterior",
        "limite_novo",
        # Quantos lotes a suspensão do consumidor parou.
        "lotes_interrompidos",
        # Contingência: `tpEmis` (faz parte da chave de acesso), quem autorizou (SVC-AN, SVC-RS, normal) e se a
        # transmissão saiu depois do prazo do manual. Identificadores públicos do leiaute, não dado de cliente.
        "tp_emis",
        "autorizador",
        "fora_do_prazo",
        # Cancelamento por substituição da NFC-e (110112): chave de acesso da substituta (`chNFeRef`), identificador
        # público do documento como a própria `chave`.
        "chave_substituta",
        # Acesso delegado e exportação em lote (ADR 0025): o que foi concedido (escopos, documentos, direções,
        # janela e prazo) e o que saiu (quantidade de itens, tamanho e SHA-256 do ZIP). Parâmetros do pedido, não
        # dado de cliente: nenhuma chave de acesso nem conteúdo de XML entra aqui.
        "escopos",
        # Rotação e revogação de chave: os prefixos (como em `ator`), nunca a chave nem o hash.
        "prefixo_anterior",
        "prefixo_novo",
        # Quando a credencial caiu: o registro vem depois do corte (`app/tenants/revogacao.py`).
        "revogada_em",
        # O antes de uma troca de chave e até quando a anterior ainda vale.
        "escopos_anteriores",
        "expira_em_anterior",
        "sobreposicao_ate",
        "documentos",
        "direcoes",
        "periodo_inicio",
        "periodo_fim",
        "expira_em",
        "itens",
        "bytes",
        "sha256",
        # Troca das credenciais de um consumidor e adoção por serviço: ids, separados por vírgula.
        "credenciais_encerradas",
        "credenciais_poupadas",
        "credencial_emitida",
        "chaves_revogadas",
        "consumidores",
        "servico",
        # Recusa de chave de serviço: a última que entra na trilha neste minuto.
        "teto_da_trilha",
        # Servidor MCP (V7 §10.7): o nome da ferramenta chamada, como `acao`. Nome de catálogo do servidor, não dado de
        # cliente; os argumentos não entram (a chave de idempotência vira resumo em `recurso_id`, o modelo só do catálogo).
        "ferramenta",
        # Consulta que achou o cancelamento: a rota que perguntou, com o nome dela na trilha. Nome do catálogo do serviço.
        "rota",
    }
)


class DetalheInvalido(ValueError):
    """Campo fora da lista: recusar é melhor que gravar PII sem perceber."""


def _limpar_detalhe(detalhe: dict[str, Any] | None) -> dict[str, Any] | None:
    if detalhe is None:
        return None
    proibidas = sorted(set(detalhe) - CHAVES_PERMITIDAS)
    if proibidas:
        raise DetalheInvalido("campo não permitido na auditoria: " + ", ".join(proibidas))
    return {chave: str(valor) for chave, valor in detalhe.items() if valor is not None}


async def registrar(
    sessao: AsyncSession,
    *,
    acao: str,
    recurso_tipo: str,
    ator: str,
    tenant_id: uuid.UUID | None = None,
    recurso_id: str | None = None,
    resultado: str | None = None,
    detalhe: dict[str, Any] | None = None,
    consumidor_id: uuid.UUID | None = None,
) -> AuditoriaEvento:
    """Grava um evento encadeado. Não faz commit: entra na transação de quem chamou.

    Trava a cabeça da cadeia do tenant até o fim da transação (ADR 0041): chame depois das outras travas.

    `consumidor_id` omitido = o consumidor que a autenticação desta requisição resolveu (ADR 0015): o dono do
    tenant ou o vinculado, conforme a credencial usada. Fora de requisição (worker) fica `NULL`.
    """
    limpo = _limpar_detalhe(detalhe)
    if limpo is not None and tenant_id is not None and "idempotency_key" in limpo:
        limpo["idempotency_key"] = auditoria_cadeia.resumo_do_chamador(
            tenant_id, limpo["idempotency_key"]
        )
    evento = AuditoriaEvento(
        tenant_id=tenant_id,
        consumidor_id=consumidor_id or contexto_consumidor.atual(),
        acao=acao,
        recurso_tipo=recurso_tipo,
        recurso_id=recurso_id,
        ator=ator,
        resultado=resultado,
        detalhe=limpo,
    )
    # O que a operação já mudou na sessão vai ao banco antes: gravar a linha a trava, e a cabeça da cadeia é a última.
    await sessao.flush()
    await auditoria_cadeia.encadear(sessao, evento)
    sessao.add(evento)
    await sessao.flush()
    return evento


async def registrar_a_parte(sessao: AsyncSession, **campos: Any) -> AuditoriaEvento:
    """Grava e **confirma** o evento numa transação própria, com conexão do pool da trilha (`app/db/trilha.py`).

    Para quem precisa deixar um fato na trilha e em seguida chama a rede (autorizador, prefeitura, SEFIN, LCR) com a
    transação da operação ainda aberta: `registrar` trava a cabeça da cadeia do tenant até o commit de quem chamou, e uma
    trava segura durante a espera pára toda operação do tenant que audita (e, se a operação abrir outra sessão do mesmo
    tenant no meio do caminho, a espera é dela mesma). Aqui a trava dura só o tempo do commit.

    Só serve a fato que **aconteceu** e vale mesmo que a operação desfaça (a conferência da revogação, por exemplo). Evento
    que descreve o desfecho da operação fica na transação dela, depois da rede: `registrar`. Aceita os mesmos campos.

    Se a transação de `sessao` já segura a cabeça de uma cadeia (quem chamou auditou antes), a segunda conexão
    esperaria por ela, e ela pela segunda: o PostgreSQL não vê esse impasse, porque um dos lados espera no processo.
    Nesse caso o evento entra na própria transação de `sessao`, que já tem a trava.

    Sem conseguir gravar, levanta `TRILHA_INDISPONIVEL`: quem chama ainda não assinou nem enviou nada.
    """
    if await auditoria_cadeia.segura_cabeca(sessao):
        return await registrar(sessao, **campos)
    async with transacao_da_trilha() as propria:
        return await registrar(propria, **campos)


__all__ = ["CHAVES_PERMITIDAS", "DetalheInvalido", "registrar", "registrar_a_parte"]
