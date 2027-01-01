"""Transporte autenticado do tenant: o **único** ponto que monta o mTLS com o A1 do cofre.

Os webservices da SEFAZ (NF-e, NFC-e, CT-e, MDF-e, Ambiente Nacional) exigem TLS mútuo: a conexão precisa
apresentar o certificado A1 do emitente. Antes, a dependência das rotas devolvia `TransporteHTTP()` cru — sem
certificado de cliente —, e os testes nunca acusaram porque sobrescrevem a dependência com um dublê. Contra o
autorizador real nenhuma dessas chamadas autenticaria.

Regras que este módulo garante:

- **certificado do próprio tenant**: a busca é por `tenant_id`; não existe caminho para o certificado de outro;
- **erro estável antes de qualquer conexão**: sem certificado ativo → `CERTIFICADO_AUSENTE`; vencido →
  `CERTIFICADO_VENCIDO` (levantado por `abrir_para_uso`). Nada é enviado nesses casos;
- **uso registrado e durável**: a abertura passa por `certificados.abrir_para_uso`, que grava a linha em
  `certificado_usos` com a operação nomeada (inclusive quando falha), numa transação própria commitada na hora:
  o registro sobrevive a rota de leitura sem commit e a rollback da rota, e não leva junto nada da requisição;
- **chave privada em claro só na memória**: o contexto TLS vem de `CertificadoA1.ssl_context()`, que passa a chave
  pelo disco cifrada com senha de uso único e apaga o arquivo ao sair, também em erro. Nada aqui loga ou devolve o certificado;
- **verificação do servidor ligada**: o contexto é o padrão do Python com as raízes do sistema (ICP-Brasil no
  Windows), sem `CERT_NONE` nem `check_hostname=False`.

- **abertura preguiçosa**: as rotas recebem `TransporteDoTenant`, que só busca e abre o certificado na primeira
  chamada de rede de verdade. O que não chega ao autorizador (repetição idempotente, recusa de cota, simulação)
  nunca toca o cofre nem grava uso falso, e a ordem das recusas da rota fica a mesma de antes. Duas chamadas na
  mesma requisição abrem o certificado uma vez só.

- **documento de simulação não chega aqui à rede**: antes de abrir o certificado, `simulador_do_assunto` lê de que
  documento a mensagem trata; o que foi emitido em simulação é respondido pelo simulador do modelo.

A `action` e a versão SOAP **não** são do certificado: são da chamada (`para_servico`, `enviar_ao_servico`,
`ClienteSefaz.chamar(servico=...)`, com a entrada do registro `app.core.servicos_soap`).
"""

from __future__ import annotations

import ssl
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings
from app.core.resiliencia import marcar_resposta_simulada
from app.nfe.transporte import TransporteHTTP, enviar_ao_servico

#: Operação registrada em `certificado_usos` quando o certificado abre a conexão com o autorizador.
OPERACAO_TRANSMISSAO = "transmissao"


async def certificado_para_conexao(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    operacao: str = OPERACAO_TRANSMISSAO,
    ambiente: str | None = None,
    settings: Settings | None = None,
) -> CertificadoA1:
    """Abre o A1 ativo do tenant para apresentar em mTLS, com o uso registrado.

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
    # A linha de uso vai em transação **própria**, commitada na hora, sucesso ou falha. Na transação da rota ela
    # dependia do destino da requisição: rota de leitura não faz commit, rota que recusa depois da chamada faz
    # rollback — e o uso do A1 que de fato foi apresentado no mTLS sumia da auditoria.
    return await certificados.abrir_para_uso(
        sessao, registro, operacao=operacao, ambiente=ambiente, settings=settings, uso_a_parte=True
    )


def contexto_tls(certificado: CertificadoA1) -> ssl.SSLContext:
    """Contexto TLS com o certificado de cliente e a verificação do servidor ligada."""
    try:
        return certificado.ssl_context()
    except ssl.SSLError as exc:
        # `ssl.SSLError` é `OSError`: sem esta tradução, o `ClienteSefaz` o leria como queda de rede (transitória,
        # conta no circuito da UF). É defeito do certificado do tenant, não do autorizador.
        raise ErroCertificado(
            f"o certificado A1 deste tenant não pôde ser carregado para o TLS ({type(exc).__name__})"
        ) from exc


async def transporte_do_tenant(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    operacao: str = OPERACAO_TRANSMISSAO,
    ambiente: str | None = None,
    settings: Settings | None = None,
) -> TransporteHTTP:
    """Abre o A1 ativo do tenant e devolve o transporte HTTP com o certificado de cliente."""
    certificado = await certificado_para_conexao(
        sessao, tenant_id, operacao=operacao, ambiente=ambiente, settings=settings
    )
    return TransporteHTTP(ssl_context=contexto_tls(certificado))


@dataclass
class _Abertura:
    """Transporte já aberto, compartilhado pelas cópias de um mesmo `TransporteDoTenant`."""

    transporte: TransporteHTTP | None = None


class TransporteDoTenant:
    """Transporte do tenant com abertura preguiçosa do certificado (mTLS).

    Implementa `enviar` e `para_servico` como o `TransporteHTTP`. Na primeira chamada de `enviar` abre o A1 por
    `transporte_do_tenant` (erro estável, uso registrado, nenhuma conexão em caso de falha) e guarda o
    transporte aberto; as cópias feitas por `para_servico` compartilham essa abertura.
    """

    def __init__(
        self,
        sessao: AsyncSession,
        tenant_id: uuid.UUID,
        *,
        operacao: str = OPERACAO_TRANSMISSAO,
        ambiente: str | None = None,
        settings: Settings | None = None,
        soap_action: str = "",
        soap_versao: str = "1.2",
        abertura: _Abertura | None = None,
    ) -> None:
        self._sessao = sessao
        self._tenant_id = tenant_id
        self._operacao = operacao
        self._ambiente = ambiente
        self._settings = settings
        self._soap_action = soap_action
        self._soap_versao = soap_versao
        self._abertura = abertura if abertura is not None else _Abertura()

    def para_servico(self, *, soap_action: str, soap_versao: str) -> TransporteDoTenant:
        return TransporteDoTenant(
            self._sessao,
            self._tenant_id,
            operacao=self._operacao,
            ambiente=self._ambiente,
            settings=self._settings,
            soap_action=soap_action,
            soap_versao=soap_versao,
            abertura=self._abertura,
        )

    async def conferir_validade(self) -> None:
        """Pelo cadastro, sem abrir o PFX nem gravar uso: certificado vencido não entra na vez do interessado."""
        registro = await certificados.ativo(self._sessao, self._tenant_id)
        if registro is None or registro.valido_ate is None:
            return
        if registro.valido_ate <= datetime.now(UTC):
            raise ErroDeCliente(
                CodigoErro.CERTIFICADO_VENCIDO,
                detalhe=f"o certificado ativo venceu em {registro.valido_ate.date().isoformat()}",
            )

    async def abrir(self) -> TransporteHTTP:
        """O transporte com o certificado; abre na primeira vez e reaproveita depois."""
        if self._abertura.transporte is None:
            self._abertura.transporte = await transporte_do_tenant(
                self._sessao,
                self._tenant_id,
                operacao=self._operacao,
                ambiente=self._ambiente,
                settings=self._settings,
            )
        return self._abertura.transporte

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        # Na chamada: os simuladores dependem do cliente SOAP.
        from app.contrato_v2.documento_simulado import simulador_do_assunto

        simulador = await simulador_do_assunto(self._sessao, self._tenant_id, corpo)
        if simulador is not None:
            marcar_resposta_simulada()
        return await enviar_ao_servico(
            simulador if simulador is not None else await self.abrir(),
            url=url,
            corpo=corpo,
            timeout_s=timeout_s,
            soap_action=self._soap_action,
            soap_versao=self._soap_versao,
        )


__all__ = [
    "OPERACAO_TRANSMISSAO",
    "TransporteDoTenant",
    "certificado_para_conexao",
    "contexto_tls",
    "transporte_do_tenant",
]
