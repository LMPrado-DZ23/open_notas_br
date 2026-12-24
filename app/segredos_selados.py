"""Inventário único do que o banco guarda selado com a chave-mestra.

É a lista que a rotação percorre (`scripts/rotacionar_chave_mestra.py`). O contexto (AAD) de cada coluna vem da função que
o serviço usa ao selar: uma cópia dela já divergiu do serviço uma vez, e a rotação abortava. Coluna ou selagem nova fora
daqui reprova em `tests/test_segredos_selados.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.core.crypto import Cofre, aad_do_tenant
from app.db.models.consumidor import Consumidor
from app.db.models.contrato_v2 import CredencialNfce
from app.db.models.credencial_municipal import CredencialMunicipalTenant
from app.db.models.credencial_transportador import CredencialTransportador
from app.db.models.frete import FreteCredencial
from app.db.models.integra_contador import CredencialIntegraContador, ProcuradorIntegraContador
from app.db.models.responsavel_tecnico import CsrtTenant
from app.db.models.tenant import Tenant, TenantCertificate
from app.integra_contador import servico as integra_contador
from app.nfe import csc
from app.nfe import responsavel_tecnico_servico as responsavel_tecnico
from app.nfse import credenciais as credenciais_municipais
from app.transportes import registro as transportador
from app.webhooks import segredo as webhook


@dataclass(frozen=True, slots=True)
class Selado:
    modelo: type[Any]
    colunas: tuple[str, ...]
    #: Contexto da selagem, a partir da linha.
    aad: Callable[[Any], bytes]
    #: Abertura do serviço, quando ele aceita mais de um contexto; `None` = só o `aad`.
    abertura: Callable[[Cofre, bytes, Any], bytes] | None = None

    @property
    def tabela(self) -> str:
        return str(self.modelo.__tablename__)

    def abrir(self, cofre: Cofre, envelope: bytes, linha: Any) -> bytes:
        if self.abertura is not None:
            return self.abertura(cofre, envelope, linha)
        return cofre.abrir(envelope, aad=self.aad(linha))


_WEBHOOK = ("webhook_secret_selado", "webhook_secret_anterior_selado")

INVENTARIO: tuple[Selado, ...] = (
    # `senha_selada` é de antes de a senha ir no mesmo envelope do PFX: nada a grava hoje.
    Selado(TenantCertificate, ("pfx_selado", "senha_selada"), lambda c: aad_do_tenant(c.tenant_id)),
    Selado(Tenant, _WEBHOOK, webhook.aad, webhook.abrir),
    Selado(Consumidor, _WEBHOOK, webhook.aad, webhook.abrir),
    Selado(
        CredencialMunicipalTenant,
        tuple(credenciais_municipais.COLUNA_DO_CAMPO.values()),
        lambda c: credenciais_municipais.aad(c.tenant_id, c.codigo_ibge),
    ),
    Selado(
        FreteCredencial,
        ("access_token_selado", "refresh_token_selado"),
        lambda f: aad_do_tenant(f.tenant_id),
    ),
    Selado(CredencialNfce, ("csc_selado",), lambda c: csc.aad(c.tenant_id, c.uf, c.ambiente)),
    Selado(
        CredencialTransportador,
        ("numero_selado",),
        lambda c: transportador.aad(c.tenant_id, c.cnpj, c.tipo),
    ),
    Selado(
        CsrtTenant,
        ("csrt_selado",),
        lambda c: responsavel_tecnico.aad(c.tenant_id, c.uf, c.id_csrt),
    ),
    Selado(
        CredencialIntegraContador,
        ("credencial_selada",),
        lambda c: integra_contador.aad(c.tenant_id, c.contratante_cnpj),
    ),
    Selado(
        ProcuradorIntegraContador,
        ("token_selado",),
        lambda p: integra_contador.aad_procurador(p.tenant_id, p.procurador),
    ),
)

__all__ = ["INVENTARIO", "Selado"]
