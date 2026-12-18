"""Driver genérico ABRASF 2.04: monta, assina, valida, envelopa, transmite e interpreta.

**Nada de município no código.** URL, versão de SOAP e as flags de assinatura chegam pela
`ConfiguracaoAbrasf204`, que vem do registro (`municipios_nfse`, ver `roteamento.py`). O transporte é
injetado: nos testes é um dublê que devolve retornos sintéticos no leiaute oficial; nenhum teste fala com
prefeitura.

Credencial de webservice (`usuario_ws`/`senha_ws` do cofre): o padrão 2.04 autentica por certificado e
**não** define campo de usuário/senha na mensagem. Quando o registro do município exige credencial, ela é
entregue ao transporte, que decide o mecanismo (ex.: cabeçalho HTTP) conforme o manual do município. Ela
nunca entra no XML, no log, na mensagem de erro nem no `ResultadoDriver` — inclusive quando o transporte
falha citando-a ou o provedor a ecoa: a resposta do transporte é mascarada **antes** de ser lida, então
XML guardado, mensagens, NFS-e e `repr` saem mascarados. Formas cobertas: texto puro, escapado em XML,
codificado em URL, Base64 de cada segredo e do par `usuario:senha` (Basic Auth); a troca vai do mais longo
para o mais curto, para um segredo prefixo de outro não deixar sufixo. Se a máscara tirar o retorno do
leiaute (segredo igual a um valor do XML), o resultado é "retorno inválido", nunca sucesso.

Correspondência: retorno de sucesso só vale se corresponder ao pedido — RPS (número, série, tipo),
`NumeroLote`, `Prestador` e, no cancelamento, a nota confirmada. Divergência vira o erro estável
`RETORNO_NAO_CORRESPONDE`, nunca sucesso.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import quote
from xml.sax.saxutils import escape

from lxml import etree

from app.certificates.cofre import CertificadoA1
from app.core import rastreamento
from app.core.xml_seguro import ler_xml_externo
from app.nfse.abrasf204 import assinatura
from app.nfse.abrasf204.assinatura import ErroAssinaturaAbrasf
from app.nfse.abrasf204.esquema import ErroLeiauteAbrasf
from app.nfse.abrasf204.modelo import (
    CpfCnpj,
    FiltroNfse,
    IdentificacaoPessoa,
    IdentificacaoRps,
    Lote,
    PedidoCancelamento,
    Rps,
)
from app.nfse.abrasf204.montagem import (
    exigir_ids_unicos,
    montar_cabecalho,
    montar_cancelar,
    montar_consulta_faixa,
    montar_consulta_lote,
    montar_consulta_rps,
    montar_consulta_servicos,
    montar_gerar_nfse,
    montar_lote,
    montar_pedido_cancelamento,
    montar_rps,
    montar_substituir,
    serializar,
    validar_lote,
)
from app.nfse.abrasf204.retorno import RetornoAbrasf, interpretar
from app.nfse.abrasf204.soap import VERSOES_SOAP, ErroSoap, Operacao, desenvelopar, envelopar
from app.nfse.drivers import CategoriaErro, ResultadoDriver
from app.webhooks.service import ErroWebhook, validar_destino

logger = logging.getLogger(__name__)

MASCARA = "***"
#: Código estável do retorno que não corresponde ao pedido enviado.
CODIGO_RETORNO_DIVERGENTE = "RETORNO_NAO_CORRESPONDE"


class ErroTransporteAbrasf(Exception):
    """Falha de rede/TLS/HTTP ao falar com o webservice municipal. O transporte levanta esta."""


@dataclass(frozen=True, slots=True)
class CredencialWs:
    """Usuário e senha de webservice abertos do cofre. `repr` não mostra nada."""

    usuario: str | None = field(default=None, repr=False)
    senha: str | None = field(default=None, repr=False)

    def segredos(self) -> tuple[str, ...]:
        """Cada segredo nas formas em que o transporte pode tê-lo escrito, do mais longo ao mais curto."""
        brutos = [valor for valor in (self.usuario, self.senha) if valor]
        if self.usuario and self.senha:
            brutos.append(f"{self.usuario}:{self.senha}")
        entidades = {'"': "&quot;", "'": "&apos;"}
        formas = {
            forma
            for bruto in brutos
            for forma in (
                bruto,
                escape(bruto, entidades),
                # `outputXML` é XML dentro de texto do envelope: o eco chega escapado duas vezes.
                escape(escape(bruto, entidades), entidades),
                quote(bruto, safe=""),
                base64.b64encode(bruto.encode()).decode(),
            )
        }
        return tuple(sorted(formas, key=lambda forma: (-len(forma), forma)))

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
        try:
            # Mesma política de destino dos webhooks: sem host interno, IP não global ou forma numérica.
            validar_destino(self.url)
        except ErroWebhook as exc:
            raise ValueError(f"URL de webservice municipal recusada: {exc}") from exc
        if self.versao_soap not in VERSOES_SOAP:
            raise ValueError(f"versão de SOAP não suportada: {self.versao_soap!r}")


IdRps = tuple[int, str, int]


def _documento(cpf_cnpj: CpfCnpj) -> str:
    return cpf_cnpj.cnpj or cpf_cnpj.cpf or ""


def _id(identificacao: IdentificacaoRps) -> IdRps:
    return (int(identificacao.numero), identificacao.serie, int(identificacao.tipo))


def _ids(lista: tuple[Rps, ...] | list[Rps]) -> frozenset[IdRps]:
    return frozenset(_id(rps.identificacao) for rps in lista)


@dataclass(frozen=True, slots=True)
class _Esperado:
    """O que o pedido enviado obriga o retorno de sucesso a conter."""

    prestador: str | None = None
    #: Conjunto exato de RPS que precisam ter NFS-e no retorno (`None` = não conferir).
    rps: frozenset[IdRps] | None = None
    numero_lote: int | None = None
    nfse_cancelada: tuple[int, str, int] | None = None
    #: Número da NFS-e que o pedido de substituição manda cancelar.
    nfse_substituida: int | None = None
    #: Quem consulta as NFS-e tomadas: tem de ser o tomador ou o intermediário de cada nota devolvida.
    consulente: str | None = None

    def divergencia(self, retorno: RetornoAbrasf) -> str | None:
        """Descrição da primeira divergência entre retorno de sucesso e pedido, ou `None`."""
        if not retorno.sucesso:
            return None
        if (
            self.numero_lote is not None
            and retorno.numero_lote is not None
            and int(retorno.numero_lote) != self.numero_lote
        ):
            return f"NumeroLote {retorno.numero_lote}, enviado {self.numero_lote}"
        for nfse in retorno.nfses:
            if self.prestador is not None and nfse.prestador != self.prestador:
                return f"NFS-e {nfse.numero} de outro prestador ({nfse.prestador})"
        for nfse in retorno.nfses:
            if nfse.cancelamento_de is not None:
                numero, documento = nfse.cancelamento_de
                if (int(numero), documento) != (int(nfse.numero), nfse.prestador):
                    return f"NFS-e {nfse.numero} com o cancelamento da NFS-e {numero} ({documento})"
        for nfse in retorno.nfses:
            if self.consulente is not None and self.consulente not in (
                nfse.tomador,
                nfse.intermediario,
            ):
                return f"NFS-e {nfse.numero} sem o consulente {self.consulente} como tomador ou intermediário"
        if self.rps is not None:
            recebidos = [
                None if nfse.rps is None else (int(nfse.rps[0]), nfse.rps[1], int(nfse.rps[2]))
                for nfse in retorno.nfses
            ]
            if len(recebidos) != len(self.rps) or set(recebidos) != self.rps:
                return f"RPS no retorno {sorted(map(str, recebidos))}, enviados {sorted(self.rps)}"
        if self.nfse_substituida is not None and (
            retorno.nfse_substituida is None
            or int(retorno.nfse_substituida.numero) != self.nfse_substituida
        ):
            recebida = None if retorno.nfse_substituida is None else retorno.nfse_substituida.numero
            return f"NFS-e substituída {recebida}, pedido {self.nfse_substituida}"
        if self.nfse_cancelada is not None and retorno.nfse_cancelada is not None:
            numero, documento, municipio = retorno.nfse_cancelada
            confirmada = (int(numero), documento, int(municipio))
            if confirmada != self.nfse_cancelada:
                return f"cancelamento confirmado para {confirmada}, pedido {self.nfse_cancelada}"
        return None


@dataclass(frozen=True, slots=True)
class PedidoPreparado:
    """Mensagem montada, assinada e validada no XSD, pronta para o transporte.

    Existe para o chamador gravar a **intenção** (o XML que vai sair) antes de qualquer rede: se a
    resposta nunca chegar, o registro já existe e a consulta resolve antes de qualquer reenvio.
    """

    operacao: Operacao
    envio: etree._Element
    esperado: _Esperado

    @property
    def xml(self) -> bytes:
        return serializar(self.envio)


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
        """Mascara qualquer forma de segredo da credencial que apareça no texto."""
        if self._credencial is not None:
            for segredo in self._credencial.segredos():
                texto = texto.replace(segredo, MASCARA)
        return texto

    def _ocultar_bytes(self, dados: bytes) -> bytes:
        if self._credencial is not None:
            for segredo in self._credencial.segredos():
                dados = dados.replace(segredo.encode("utf-8"), MASCARA.encode())
        return dados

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
            mensagem = "; ".join(
                erro.codigo
                + ("" if erro.rps is None else f" (RPS {'/'.join(erro.rps)})")
                + f": {erro.mensagem}"
                + ("" if erro.correcao is None else f" (correção: {erro.correcao})")
                for erro in retorno.erros
            )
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

    async def _executar(
        self, operacao: Operacao, dados: etree._Element, esperado: _Esperado
    ) -> ResultadoDriver:
        enviado = serializar(dados)
        envelope = envelopar(
            operacao,
            cabecalho=serializar(montar_cabecalho()),
            dados=enviado,
            versao_soap=self._conf.versao_soap,
        )
        contexto = {"operacao": operacao.value, "codigo_ibge": self._conf.codigo_ibge}
        try:
            with rastreamento.autorizador(f"abrasf204.{operacao.value}", url=self._conf.url):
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

        resposta = self._ocultar_bytes(resposta)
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
        divergencia = esperado.divergencia(retorno)
        if divergencia is not None:
            logger.warning("abrasf204_retorno_divergente", extra={**contexto, "erro": divergencia})
            return ResultadoDriver(
                sucesso=False,
                codigo=CODIGO_RETORNO_DIVERGENTE,
                mensagem=f"retorno não corresponde ao pedido: {divergencia}",
                xml_enviado=enviado,
                xml_retorno=recebido,
                erro_categoria=CategoriaErro.MUNICIPIO,
                extras={"retorno": retorno},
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
        try:
            preparado = self.preparar_geracao(rps)
        except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
            return self._falha_local(Operacao.GERAR_NFSE, exc)
        return await self.transmitir(preparado)

    def preparar_geracao(self, rps: Rps) -> PedidoPreparado:
        """`GerarNfse` montado, assinado e validado no XSD, para gravar a intenção antes do envio.

        Levanta `ErroLeiauteAbrasf`/`ErroAssinaturaAbrasf`: nada saiu da máquina.
        """
        return self._geracao(
            montar_gerar_nfse(self._rps_pronto(rps)), rps.identificacao, rps.prestador
        )

    def retomar_geracao(
        self, xml: bytes, identificacao: IdentificacaoRps, prestador: IdentificacaoPessoa
    ) -> PedidoPreparado:
        """O `GerarNfse` que já foi gravado, como saiu: mesmo RPS e mesma assinatura. Nada é montado de novo."""
        return self._geracao(ler_xml_externo(xml), identificacao, prestador)

    @staticmethod
    def _geracao(
        envio: etree._Element, identificacao: IdentificacaoRps, prestador: IdentificacaoPessoa
    ) -> PedidoPreparado:
        esperado = _Esperado(
            prestador=_documento(prestador.cpf_cnpj), rps=frozenset({_id(identificacao)})
        )
        return PedidoPreparado(Operacao.GERAR_NFSE, envio, esperado)

    def preparar_lote(self, lote: Lote, *, sincrono: bool) -> PedidoPreparado:
        """Manual 7.3.3: assina cada RPS isolado, agrupa e então assina o lote; valida no XSD.

        Levanta `ErroLeiauteAbrasf`/`ErroAssinaturaAbrasf`: nada saiu da máquina.
        """
        if not lote.rps:
            raise ErroLeiauteAbrasf("lote sem RPS: ListaRps exige ao menos um Rps")
        exigir_ids_unicos(lote)
        envio = montar_lote(lote, [self._rps_pronto(rps) for rps in lote.rps], sincrono=sincrono)
        if self._conf.assina_lote:
            envio = self._assinar(envio, lote.id_lote)
        validar_lote(envio)
        esperado = _Esperado(
            prestador=_documento(lote.prestador.cpf_cnpj),
            numero_lote=lote.numero_lote,
            # No assíncrono só volta protocolo: a lista de RPS é conferida na consulta do lote.
            rps=_ids(lote.rps) if sincrono else None,
        )
        operacao = (
            Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO if sincrono else Operacao.RECEPCIONAR_LOTE_RPS
        )
        return PedidoPreparado(operacao, envio, esperado)

    async def transmitir(self, preparado: PedidoPreparado) -> ResultadoDriver:
        """Envia o que `preparar_*` montou e interpreta o retorno."""
        return await self._executar(preparado.operacao, preparado.envio, preparado.esperado)

    async def _lote(self, lote: Lote, *, sincrono: bool) -> ResultadoDriver:
        try:
            preparado = self.preparar_lote(lote, sincrono=sincrono)
        except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
            operacao = (
                Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO
                if sincrono
                else Operacao.RECEPCIONAR_LOTE_RPS
            )
            return self._falha_local(operacao, exc)
        return await self.transmitir(preparado)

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
        esperado = _Esperado(
            prestador=_documento(prestador.cpf_cnpj), rps=frozenset({_id(identificacao)})
        )
        return await self._executar(operacao, envio, esperado)

    async def consultar_lote(
        self,
        protocolo: str,
        prestador: IdentificacaoPessoa,
        *,
        rps: Iterable[IdentificacaoRps] | None = None,
    ) -> ResultadoDriver:
        """`ConsultarLoteRps` (manual 7.2.6). Situação 1/2 = ainda não processado; consultar de novo.

        `rps`, quando informado, é o conjunto enviado no lote: o retorno de sucesso precisa trazer uma
        NFS-e para cada um deles, nem mais nem menos, senão é `RETORNO_NAO_CORRESPONDE`.
        """
        operacao = Operacao.CONSULTAR_LOTE_RPS
        try:
            envio = montar_consulta_lote(protocolo, prestador)
        except ErroLeiauteAbrasf as exc:
            return self._falha_local(operacao, exc)
        esperado = _Esperado(
            prestador=_documento(prestador.cpf_cnpj),
            rps=None if rps is None else frozenset(_id(identificacao) for identificacao in rps),
        )
        return await self._executar(operacao, envio, esperado)

    def preparar_substituicao(self, pedido: PedidoCancelamento, rps: Rps) -> PedidoPreparado:
        """`SubstituirNfse` (manual 7.2.5): cancela a NFS-e do `pedido` e gera a do `rps`, num só pedido.

        Assina o pedido (contribuinte, manual 7.3.5) e o RPS (conforme o município); a confirmação da
        substituição é assinada pela administração e não é verificada aqui. Levanta
        `ErroLeiauteAbrasf`/`ErroAssinaturaAbrasf`: nada saiu da máquina.
        """
        assinado = self._assinar(montar_pedido_cancelamento(pedido), pedido.id_pedido)
        envio = montar_substituir(
            assinado, self._rps_pronto(rps), id_substituicao=f"subst{rps.identificacao.numero}"
        )
        esperado = _Esperado(
            prestador=_documento(rps.prestador.cpf_cnpj),
            rps=_ids([rps]),
            nfse_substituida=pedido.numero_nfse,
        )
        return PedidoPreparado(Operacao.SUBSTITUIR_NFSE, envio, esperado)

    async def substituir_nfse(self, pedido: PedidoCancelamento, rps: Rps) -> ResultadoDriver:
        """`preparar_substituicao` + `transmitir`, para quem não precisa gravar a intenção antes."""
        try:
            preparado = self.preparar_substituicao(pedido, rps)
        except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
            return self._falha_local(Operacao.SUBSTITUIR_NFSE, exc)
        return await self.transmitir(preparado)

    async def consultar_nfse_prestada(
        self,
        prestador: IdentificacaoPessoa,
        filtro: FiltroNfse,
        *,
        pagina: int = 1,
        tomador: IdentificacaoPessoa | None = None,
        intermediario: IdentificacaoPessoa | None = None,
    ) -> ResultadoDriver:
        """`ConsultarNfseServicoPrestado` (manual 7.2.8): NFS-e do prestador por número ou período."""
        operacao = Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO
        try:
            envio = montar_consulta_servicos(
                "ConsultarNfseServicoPrestadoEnvio",
                ("Prestador", prestador),
                filtro,
                pagina=pagina,
                outros=(("Tomador", tomador), ("Intermediario", intermediario)),
            )
        except ErroLeiauteAbrasf as exc:
            return self._falha_local(operacao, exc)
        esperado = _Esperado(prestador=_documento(prestador.cpf_cnpj))
        return await self._executar(operacao, envio, esperado)

    async def consultar_nfse_tomada(
        self,
        consulente: IdentificacaoPessoa,
        filtro: FiltroNfse,
        *,
        pagina: int = 1,
        prestador: IdentificacaoPessoa | None = None,
        tomador: IdentificacaoPessoa | None = None,
        intermediario: IdentificacaoPessoa | None = None,
    ) -> ResultadoDriver:
        """`ConsultarNfseServicoTomado` (manual 7.2.9): NFS-e em que o consulente é tomador ou intermediário."""
        operacao = Operacao.CONSULTAR_NFSE_SERVICO_TOMADO
        try:
            envio = montar_consulta_servicos(
                "ConsultarNfseServicoTomadoEnvio",
                ("Consulente", consulente),
                filtro,
                pagina=pagina,
                outros=(
                    ("Prestador", prestador),
                    ("Tomador", tomador),
                    ("Intermediario", intermediario),
                ),
            )
        except ErroLeiauteAbrasf as exc:
            return self._falha_local(operacao, exc)
        esperado = _Esperado(consulente=_documento(consulente.cpf_cnpj))
        return await self._executar(operacao, envio, esperado)

    async def consultar_nfse_faixa(
        self, prestador: IdentificacaoPessoa, inicial: int, final: int, *, pagina: int = 1
    ) -> ResultadoDriver:
        """`ConsultarNfsePorFaixa` (manual 7.2.10): NFS-e do prestador entre dois números."""
        operacao = Operacao.CONSULTAR_NFSE_POR_FAIXA
        try:
            envio = montar_consulta_faixa(prestador, inicial, final, pagina=pagina)
        except ErroLeiauteAbrasf as exc:
            return self._falha_local(operacao, exc)
        esperado = _Esperado(prestador=_documento(prestador.cpf_cnpj))
        return await self._executar(operacao, envio, esperado)

    async def cancelar_nfse(self, pedido: PedidoCancelamento) -> ResultadoDriver:
        """`CancelarNfse` (manual 7.2.4) com o pedido assinado pelo contribuinte (manual 7.3.5)."""
        try:
            preparado = self.preparar_cancelamento(pedido)
        except (ErroLeiauteAbrasf, ErroAssinaturaAbrasf) as exc:
            return self._falha_local(Operacao.CANCELAR_NFSE, exc)
        return await self.transmitir(preparado)

    def preparar_cancelamento(self, pedido: PedidoCancelamento) -> PedidoPreparado:
        """`CancelarNfse` montado, assinado e validado no XSD, para gravar a intenção antes do envio.

        Levanta `ErroLeiauteAbrasf`/`ErroAssinaturaAbrasf`: nada saiu da máquina.
        """
        assinado = self._assinar(montar_pedido_cancelamento(pedido), pedido.id_pedido)
        envio = montar_cancelar(assinado)
        esperado = _Esperado(
            nfse_cancelada=(
                pedido.numero_nfse,
                _documento(pedido.cpf_cnpj),
                int(pedido.codigo_municipio),
            )
        )
        return PedidoPreparado(Operacao.CANCELAR_NFSE, envio, esperado)
