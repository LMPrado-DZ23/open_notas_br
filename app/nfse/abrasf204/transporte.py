"""Transporte HTTPS do webservice ABRASF 2.04 com o certificado A1 do tenant (mTLS).

Não monta TLS por conta própria: delega a `TransporteDoTenant` (`app/nfe/transporte_tenant.py`), o ponto
único que abre o A1 do cofre, registra o uso em `certificado_usos` e devolve erro estável
(`CERTIFICADO_AUSENTE`/`CERTIFICADO_VENCIDO`) antes de qualquer conexão. A abertura é preguiçosa: o que não
chega ao webservice (falha local de leiaute ou de assinatura) não toca o cofre.

O envio passa por `enviar_ao_servico` com a `soapAction` e a versão SOAP da operação (WSDL 2.04: SOAP 1.1,
`text/xml` e cabeçalho `SOAPAction`).

**Credencial de webservice.** O padrão 2.04 não define campo nem cabeçalho de usuário/senha, e nenhum
registro municipal diz o mecanismo. Este transporte recusa credencial em vez de escolher um — o serviço de
emissão já recusa antes, com `NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO`; a recusa aqui protege quem usar o
transporte por outro caminho.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.nfe.transporte import ErroTransporte, enviar_ao_servico
from app.nfe.transporte_tenant import TransporteDoTenant
from app.nfse.abrasf204.driver import CredencialWs, ErroTransporteAbrasf

#: Operação registrada em `certificado_usos` quando o A1 abre a conexão com o webservice municipal.
OPERACAO_TRANSMISSAO_MUNICIPAL = "transmissao_nfse_municipal"

#: Tempo máximo de uma chamada ao webservice municipal, em segundos.
TIMEOUT_PADRAO_S = 30.0


class TransporteAbrasfDoTenant:
    """`TransporteSoapAbrasf` do tenant: mTLS com o A1 ativo, aberto na primeira chamada de rede."""

    def __init__(
        self,
        sessao: AsyncSession,
        tenant_id: uuid.UUID,
        *,
        ambiente: str | None = None,
        settings: Settings | None = None,
        timeout_s: float = TIMEOUT_PADRAO_S,
    ) -> None:
        self._tenant = TransporteDoTenant(
            sessao,
            tenant_id,
            operacao=OPERACAO_TRANSMISSAO_MUNICIPAL,
            ambiente=ambiente,
            settings=settings,
        )
        self._timeout_s = timeout_s

    async def enviar(
        self,
        *,
        url: str,
        corpo: bytes,
        acao_soap: str,
        versao_soap: str,
        credencial: CredencialWs | None,
    ) -> bytes:
        if credencial is not None:
            raise ErroTransporteAbrasf(
                "o padrão ABRASF 2.04 não define como enviar credencial de webservice; nada foi enviado"
            )
        try:
            return await enviar_ao_servico(
                self._tenant,
                url=url,
                corpo=corpo,
                timeout_s=self._timeout_s,
                soap_action=acao_soap,
                soap_versao=versao_soap,
            )
        except ErroTransporte as exc:
            raise ErroTransporteAbrasf(str(exc)) from exc


__all__ = ["OPERACAO_TRANSMISSAO_MUNICIPAL", "TransporteAbrasfDoTenant"]
