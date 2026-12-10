"""Driver genérico ABRASF 2.04: monta, assina, valida, envelopa, transmite e interpreta.

**Nada de município no código.** URL, versão de SOAP e as flags de assinatura chegam pela
`ConfiguracaoAbrasf204`, que vem do registro (`municipios_nfse`, ver `roteamento.py`). O transporte é
injetado: nos testes é um dublê que devolve retornos sintéticos no leiaute oficial; nenhum teste fala com
prefeitura.

Credencial de webservice (`usuario_ws`/`senha_ws` do cofre): o padrão 2.04 autentica por certificado e
**não** define campo de usuário/senha na mensagem. Quando o registro do município exige credencial, ela é
entregue ao transporte, que decide o mecanismo (ex.: cabeçalho HTTP) conforme o manual do município. Ela
nunca entra no XML, no log, na mensagem de erro nem no `ResultadoDriver` — inclusive quando o transporte
falha citando-a, o texto é mascarado antes de sair daqui.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Protocol

from lxml import etree

from app.certificates.cofre import CertificadoA1
from app.nfse.abrasf204 import assinatura
from app.nfse.abrasf204.assinatura import ErroAssinaturaAbrasf
from app.nfse.abrasf204.esquema import ErroLeiauteAbrasf
from app.nfse.abrasf204.modelo import (
    IdentificacaoPessoa,
    IdentificacaoRps,
    Lote,
    PedidoCancelamento,
    Rps,
)
from app.nfse.abrasf204.montagem import (
    montar_cabecalho,
    montar_cancelar,
    montar_consulta_lote,
    montar_consulta_rps,
    montar_gerar_nfse,
    montar_lote,
    montar_pedido_cancelamento,
    montar_rps,
    serializar,
    validar_lote,
)
from app.nfse.abrasf204.retorno import RetornoAbrasf, interpretar
from app.nfse.abrasf204.soap import VERSOES_SOAP, ErroSoap, Operacao, desenvelopar, envelopar
from app.nfse.drivers import CategoriaErro, ResultadoDriver

logger = logging.getLogger(__name__)

MASCARA = "***"


class ErroTransporteAbrasf(Exception):
    """Falha de rede/TLS/HTTP ao falar com o webservice municipal. O transporte levanta esta."""


@dataclass(frozen=True, slots=True)
class CredencialWs:
    """Usuário e senha de webservice abertos do cofre. `repr` não mostra nada."""

    usuario: str | None = field(default=None, repr=False)
    senha: str | None = field(default=None, repr=False)

    def segredos(self) -> tuple[str, ...]:
        return tuple(valor for valor in (self.usuario, self.senha) if valor)

    def __repr__(self) -> str:
        return f"CredencialWs({MASCARA})"


class TransporteSoapAbrasf(Protocol):
    """Transporte HTTPS do webservice municipal. Injetado; os testes usam dublê."""

    async def enviar(
        self,
        *,
        url: str,
        corpo: bytes,
        acao_soap: str,
        versao_soap: str,
        credencial: CredencialWs | None,
    ) -> bytes: ...


@dataclass(frozen=True, slots=True)
class ConfiguracaoAbrasf204:
    """O que varia por município, vindo do registro. Nunca preenchido no código por cidade."""

    codigo_ibge: str
    url: str
    versao_soap: str = "1.1"
    assina_rps: bool = True
    assina_lote: bool = True

    def __post_init__(self) -> None:
        if not self.url.startswith("https://"):
            raise ValueError("URL de webservice municipal precisa ser https")
        if self.versao_soap not in VERSOES_SOAP:
            raise ValueError(f"versão de SOAP não suportada: {self.versao_soap!r}")


class DriverAbrasf204:
    """Operações síncronas do WSDL 2.04, mais a recepção assíncrona de lote."""

    nome = "abrasf_2_04"

    def __init__(
        self,
        *,
        configuracao: ConfiguracaoAbrasf204,
        transporte: TransporteSoapAbrasf,
        certificado: CertificadoA1 | None = None,
        credencial: CredencialWs | None = None,
    ) -> None:
        self._conf = configuracao
        self._transporte = transporte
        self._certificado = certificado
        self._credencial = credencial

    # -- utilitários ---------------------------------------------------------------------------

    def _ocultar(self, texto: str) -> str:
        """Mascara qualquer segredo da credencial que apareça no texto."""
        if self._credencial is not None:
            for segredo in self._credencial.segredos():
                texto = texto.replace(segredo, MASCARA)
        return texto

    def _assinar(self, elemento: etree._Element, id_referencia: str) -> etree._Element:
        if self._certificado is None:
            raise ErroAssinaturaAbrasf(
                f"o município {self._conf.codigo_ibge} exige assinatura e nenhum certificado foi informado"
            )
        return assinatura.assinar(elemento, self._certificado, id_referencia=id_referencia)

    def _falha_local(self, operacao: Operacao, exc: Exception) -> ResultadoDriver:
        categoria = (
            CategoriaErro.INTERNO
            if isinstance(exc, ErroAssinaturaAbrasf)
            else CategoriaErro.VALIDACAO
        )
        logger.warning(
            "abrasf204_falha_local",
            extra={"operacao": operacao.value, "codigo_ibge": self._conf.codigo_ibge},
        )
        return ResultadoDriver(
            sucesso=False, mensagem=self._ocultar(str(exc)), erro_categoria=categoria
        )

    def _resultado(
        self, retorno: RetornoAbrasf, *, enviado: bytes, recebido: bytes
    ) -> ResultadoDriver:
        if retorno.erros:
            mensagem = "; ".join(f"{erro.codigo}: {erro.mensagem}" for erro in retorno.erros)
        elif not retorno.sucesso and retorno.situacao_lote is not None:
            mensagem = (
                f"lote na situação {retorno.situacao_lote.value} ({retorno.situacao_lote.name})"
            )
        else:
            mensagem = None
        return ResultadoDriver(
            sucesso=retorno.sucesso,
            codigo=retorno.erros[0].codigo if retorno.erros else None,
            mensagem=None if mensagem is None else self._ocultar(mensagem),
            xml_enviado=enviado,
            xml_retorno=recebido,
            protocolo=retorno.protocolo,
            numero_nfse=retorno.nfses[0].numero if retorno.nfses else None,
            erro_categoria=CategoriaErro.MUNICIPIO if retorno.erros else None,
            extras={"retorno": retorno},
        )

    async def _executar(self, operacao: Operacao, dados: etree._Element) -> ResultadoDriver:
        enviado = serializar(dados)
        envelope = envelopar(
            operacao,
            cabecalho=serializar(montar_cabecalho()),
            dados=enviado,
            versao_soap=self._conf.versao_soap,
        )
        contexto = {"operacao": operacao.value, "codigo_ibge": self._conf.codigo_ibge}
        try:
            resposta = await self._transporte.enviar(
                url=self._conf.url,
                corpo=envelope,
                acao_soap=operacao.acao_soap,
                versao_soap=self._conf.versao_soap,
                credencial=self._credencial,
            )
        except ErroTransporteAbrasf as exc:
            mensagem = self._ocultar(str(exc))
            logger.warning("abrasf204_transporte_falhou", extra={**contexto, "erro": mensagem})
            return ResultadoDriver(
                sucesso=False,
                mensagem=f"falha de transporte: {mensagem}",
                xml_enviado=enviado,
                erro_categoria=CategoriaErro.MUNICIPIO,
            )

        try:
            recebido = desenvelopar(operacao, resposta, versao_soap=self._conf.versao_soap)
            retorno = interpretar(operacao, recebido)
        except (ErroSoap, ErroLeiauteAbrasf) as exc:
            mensagem = self._ocultar(str(exc))
            logger.warning("abrasf204_retorno_invalido", extra={**contexto, "erro": mensagem})
            return ResultadoDriver(
                sucesso=False,
                mensagem=mensagem,
                xml_enviado=enviado,
                xml_retorno=resposta,
                erro_categoria=CategoriaErro.MUNICIPIO,
            )

        logger.info(
            "abrasf204_operacao",
            extra={
                **contexto,
                "sucesso": retorno.sucesso,
                "erros": [erro.codigo for erro in retorno.erros],
                "alertas": [alerta.codigo for alerta in retorno.alertas],
            },
        )
        return self._resultado(retorno, enviado=enviado, recebido=recebido)

    # -- operações -----------------------------------------------------------------------------

    def _rps_pronto(self, rps: Rps) -> etree._Element:
        elemento = montar_rps(rps)
        if self._conf.assina_rps:
            elemento = self._assinar(elemento, rps.id_declaracao)
        return elemento

    async def gerar_nfse(self, rps: Rps) -> ResultadoDriver:
        """`GerarNfse`: um RPS, processamento síncrono (manual 7.2.3)."""
        operacao = Operacao.GERAR_NFSE
        try:
            envio = montar_gerar_nfse(self._rps_pronto(rps))
        except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
            return self._falha_local(operacao, exc)
        return await self._executar(operacao, envio)

    async def _lote(self, lote: Lote, *, sincrono: bool) -> ResultadoDriver:
        """Manual 7.3.3: assina cada RPS isolado, agrupa e então assina o lote."""
        operacao = (
            Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO if sincrono else Operacao.RECEPCIONAR_LOTE_RPS
        )
        try:
            if not lote.rps:
                raise ErroLeiauteAbrasf("lote sem RPS: ListaRps exige ao menos um Rps")
            envio = montar_lote(
                lote, [self._rps_pronto(rps) for rps in lote.rps], sincrono=sincrono
            )
            if self._conf.assina_lote:
                envio = self._assinar(envio, lote.id_lote)
            validar_lote(envio)
        except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
            return self._falha_local(operacao, exc)
        return await self._executar(operacao, envio)

    async def enviar_lote_sincrono(self, lote: Lote) -> ResultadoDriver:
        """`RecepcionarLoteRpsSincrono` (manual 7.2.2)."""
        return await self._lote(lote, sincrono=True)

    async def recepcionar_lote(self, lote: Lote) -> ResultadoDriver:
        """`RecepcionarLoteRps`, assíncrono: devolve protocolo para `consultar_lote` (manual 7.2.1)."""
        return await self._lote(lote, sincrono=False)

    async def consultar_nfse_por_rps(
        self, identificacao: IdentificacaoRps, prestador: IdentificacaoPessoa
    ) -> ResultadoDriver:
        """`ConsultarNfsePorRps` (manual 7.2.7)."""
        operacao = Operacao.CONSULTAR_NFSE_POR_RPS
        try:
            envio = montar_consulta_rps(identificacao, prestador)
        except ErroLeiauteAbrasf as exc:
            return self._falha_local(operacao, exc)
        return await self._executar(operacao, envio)

    async def consultar_lote(
        self, protocolo: str, prestador: IdentificacaoPessoa
    ) -> ResultadoDriver:
        """`ConsultarLoteRps` (manual 7.2.6). Situação 1/2 = ainda não processado; consultar de novo."""
        operacao = Operacao.CONSULTAR_LOTE_RPS
        try:
            envio = montar_consulta_lote(protocolo, prestador)
        except ErroLeiauteAbrasf as exc:
            return self._falha_local(operacao, exc)
        return await self._executar(operacao, envio)

    async def cancelar_nfse(self, pedido: PedidoCancelamento) -> ResultadoDriver:
        """`CancelarNfse` (manual 7.2.4) com o pedido assinado pelo contribuinte (manual 7.3.5)."""
        operacao = Operacao.CANCELAR_NFSE
        try:
            assinado = self._assinar(montar_pedido_cancelamento(pedido), pedido.id_pedido)
            envio = montar_cancelar(assinado)
        except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
            return self._falha_local(operacao, exc)
        return await self._executar(operacao, envio)
