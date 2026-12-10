"""Transporte autenticado do tenant: o **único** ponto que monta o mTLS com o A1 do cofre.

Os webservices da SEFAZ (NF-e, NFC-e, CT-e, MDF-e, Ambiente Nacional) exigem TLS mútuo: a conexão precisa
apresentar o certificado A1 do emitente. Antes, a dependência das rotas devolvia `TransporteHTTP()` cru — sem
certificado de cliente —, e os testes nunca acusaram porque sobrescrevem a dependência com um dublê. Contra o
autorizador real nenhuma dessas chamadas autenticaria.

Regras que este módulo garante:

- **certificado do próprio tenant**: a busca é por `tenant_id`; não existe caminho para o certificado de outro;
- **erro estável antes de qualquer conexão**: sem certificado ativo → `CERTIFICADO_AUSENTE`; vencido →
  `CERTIFICADO_VENCIDO` (levantado por `abrir_para_uso`). Nada é enviado nesses casos;
- **uso registrado**: a abertura passa por `certificados.abrir_para_uso`, que grava a linha em
  `certificado_usos` com a operação nomeada (inclusive quando falha);
- **chave privada só em memória**: o contexto TLS vem de `CertificadoA1.ssl_context()`, que escreve o PEM em
  diretório privado temporário e o apaga ao sair — também em erro. Nada aqui loga ou devolve o certificado;
- **verificação do servidor ligada**: o contexto é o padrão do Python com as raízes do sistema (ICP-Brasil no
  Windows), sem `CERT_NONE` nem `check_hostname=False`.

A `action` e a versão SOAP **não** entram aqui: são da chamada, não do transporte (ver
`ClienteSefaz.chamar(soap_action=...)`).
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings
from app.nfe.transporte import TransporteHTTP

#: Operação registrada em `certificado_usos` quando o certificado abre a conexão com o autorizador.
OPERACAO_TRANSMISSAO = "transmissao"


async def transporte_do_tenant(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    operacao: str = OPERACAO_TRANSMISSAO,
    ambiente: str | None = None,
    settings: Settings | None = None,
) -> TransporteHTTP:
    """Abre o A1 ativo do tenant e devolve o transporte HTTP com o certificado de cliente.

    Levanta `ErroDeCliente(CERTIFICADO_AUSENTE)` sem certificado ativo e `ErroCertificado` (código
    `CERTIFICADO_VENCIDO`) com certificado vencido — em ambos os casos antes de qualquer conexão.
    """
    registro = await certificados.ativo(sessao, tenant_id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe=(
                "nenhum certificado A1 ativo para este tenant: a conexão com o autorizador exige o "
                "certificado do emitente (mTLS)"
            ),
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro, operacao=operacao, ambiente=ambiente, settings=settings
    )
    return TransporteHTTP(ssl_context=certificado.ssl_context())


__all__ = ["OPERACAO_TRANSMISSAO", "transporte_do_tenant"]
