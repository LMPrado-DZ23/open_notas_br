"""Cliente SOAP da SEFAZ com transporte injetável.

O transporte é uma interface, não `httpx` direto. Motivo: sem isso não há como testar o
cliente — e o que não é testado vira surpresa em produção. Em teste, um transporte falso
devolve respostas reais do leiaute; em produção, o transporte HTTP real entra no lugar.

**Nenhuma URL aqui.** O endpoint vem da tabela `webservices_sefaz` (R3) e é parâmetro.
"""

from __future__ import annotations

import copy
import ssl
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from lxml import etree

from app.core import rastreamento
from app.core.circuit import FalhaDaEmpresa
from app.core.rede_real import exigir_rede_real
from app.core.servicos_soap import ServicoSoap
from app.nfe.soap import (
    ErroSOAP,
    culpa_de_quem_enviou,
    desenvelopar,
    e_soap,
    envelopar,
    extrair_falha,
)


class ErroTransporte(Exception):
    """Falha de transporte: timeout, conexão, 5xx. **Transitória**."""


class ErroTransporteDaEmpresa(ErroTransporte, FalhaDaEmpresa):
    """O autorizador atendeu e recusou a conexão ou o pedido desta empresa: certificado no TLS, 4xx fora do SOAP, ou 5xx
    cujo Fault aponta o remetente. Para quem chama é a mesma falha transitória; no circuito, conta só para a empresa."""


def _falha_de_conexao(mensagem: str, exc: BaseException) -> ErroTransporte:
    """A falha de rede, separando a recusa no TLS (certificado do cliente) da queda do serviço.

    O certificado do **servidor** que não confere é defeito dele, igual para todas as empresas: conta como queda.
    """
    causa: BaseException | None = exc
    while causa is not None:
        if isinstance(causa, ssl.SSLError):
            if isinstance(causa, ssl.SSLCertVerificationError):
                break
            return ErroTransporteDaEmpresa(mensagem)
        causa = causa.__cause__ or causa.__context__
    return ErroTransporte(mensagem)


class ErroSefazDefinitivo(Exception):
    """A SEFAZ respondeu e recusou (Fault ou cStat de rejeição). **Não retentar**.

    A mensagem é só `SOAP Fault <código>` e `codigo` guarda o código (`soap:Sender`, `soap:Receiver`...). O texto do
    Fault não entra na exceção: ele pode repetir o que foi enviado (a chave com CPF, o destinatário, o passageiro), e
    o que sai daqui vai à resposta (`motivo`), ao banco (`xMotivo`, anotação da tentativa) e ao log.
    """

    def __init__(self, mensagem: str, *, codigo: str = "") -> None:
        super().__init__(mensagem)
        self.codigo = codigo


class TransporteSOAP(Protocol):
    """Contrato mínimo de transporte. Implementado por HTTP real e por dublê de teste."""

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes: ...


@runtime_checkable
class TransporteComServico(Protocol):
    """Transporte que sabe aplicar a `action` e a versão SOAP **do serviço chamado**.

    A action não é do transporte, é da chamada: uma mesma requisição de API pode falar com mais de um
    serviço (autorização e depois consulta de recibo, por exemplo) usando o mesmo certificado. Por isso o
    `ClienteSefaz` pede, a cada chamada, uma cópia ajustada ao serviço — sem reabrir o certificado.

    O dublê de teste que só implementa `enviar` continua valendo: para ele a action não existe.
    """

    def para_servico(self, *, soap_action: str, soap_versao: str) -> TransporteSOAP: ...


def para_o_servico(
    transporte: TransporteSOAP, *, soap_action: str, soap_versao: str
) -> TransporteSOAP:
    """O transporte ajustado à `action` e à versão SOAP do serviço; dublê sem `para_servico` volta igual.

    É o ponto, no nível do transporte, que qualquer chamador usa — o `ClienteSefaz` e o `TransporteDoTenant`.
    Nunca altera o transporte recebido.
    """
    if isinstance(transporte, TransporteComServico):
        return transporte.para_servico(soap_action=soap_action, soap_versao=soap_versao)
    return transporte


async def enviar_ao_servico(
    transporte: TransporteSOAP,
    *,
    url: str,
    corpo: bytes,
    timeout_s: float,
    soap_action: str,
    soap_versao: str,
) -> bytes:
    """`enviar` com a action e a versão do serviço chamado: a forma de chamar `enviar` fora deste módulo.

    É o que o `TransporteDoTenant` usa por baixo; o inventário (`tests/test_transporte_inventario.py`) reprova
    `transporte.enviar(...)` direto em `app/` — envelope de autorizador sai do `ClienteSefaz.chamar`.
    """
    servico = para_o_servico(transporte, soap_action=soap_action, soap_versao=soap_versao)
    return await servico.enviar(url=url, corpo=corpo, timeout_s=timeout_s)


@dataclass(frozen=True, slots=True)
class RespostaSefaz:
    """Resposta já desenvelopada, com o XML cru preservado para auditoria."""

    xml: bytes
    elemento: etree._Element

    def texto(self, tag: str) -> str | None:
        # O namespace é o do documento retornado (`.../nfe` ou `.../cte`), não o de NF-e fixo:
        # com o fixo, o retorno de CT-e lia `cStat` como None.
        ns = etree.QName(self.elemento).namespace
        alvo = self.elemento.find(f".//{{{ns}}}{tag}") if ns else self.elemento.find(f".//{tag}")
        return alvo.text if alvo is not None else None

    @property
    def cstat(self) -> str | None:
        return self.texto("cStat")

    @property
    def xml_fiscal(self) -> bytes:
        """O elemento fiscal serializado, sem o envelope SOAP.

        `xml` é a resposta bruta (para auditoria); `xml_fiscal` é o que os leitores de
        leiaute esperam. Confundir os dois fazia `ler()` recusar a resposta com
        "elemento não é retorno da SEFAZ: Envelope".
        """
        return etree.tostring(self.elemento)


def extrair_uf_emitente(raiz: object) -> str | None:
    """Sigla da UF do emitente (`emit/enderEmit/UF`), do XML assinado.

    A tabela `webservices_sefaz` é indexada por **sigla**, e a chave de acesso carrega o **código IBGE**
    (`52` = SVRS). Sem uma tabela oficial de-para no repositório, usar o que já temos é o certo: a UF do
    emitente está no documento assinado, e é para ela que o evento vai.
    """
    from lxml import etree

    if not isinstance(raiz, etree._Element):
        return None
    ns = {"nfe": "http://www.portalfiscal.inf.br/nfe"}
    valores = raiz.xpath(".//nfe:emit/nfe:enderEmit/nfe:UF/text()", namespaces=ns)
    return valores[0].strip().upper() if valores else None


class ClienteSefaz:
    """Envia o XML fiscal e devolve a resposta desenvelopada."""

    def __init__(self, transporte: TransporteSOAP, *, timeout_s: float = 30.0) -> None:
        self._transporte = transporte
        self._timeout = timeout_s

    async def chamar(
        self,
        *,
        url: str,
        xml_fiscal: bytes,
        servico: ServicoSoap,
        timeout_s: float | None = None,
    ) -> RespostaSefaz:
        """Envelopa, envia e desenvelopa — tudo conforme a entrada do registro de serviços.

        `servico` é a entrada de `app.core.servicos_soap`: dela saem o envelope (versão SOAP, namespace do WSDL,
        elemento de dados), a `action` e o formato do retorno. A variação do autorizador, quando existe, é
        escolhida pelo host de `url`. A action e a versão seguem juntas para o transporte: o envelope e o
        cabeçalho HTTP precisam falar a mesma versão (1.1 → `SOAPAction`; 1.2 → `action` no `Content-Type`).
        """
        if not url.startswith("https://"):
            # R3: serviço fiscal em http é dado e credencial em texto claro.
            raise ValueError("URL de webservice precisa ser https")

        servico = servico.para_url(url)
        envelope = envelopar(xml_fiscal, servico)
        transporte = para_o_servico(
            self._transporte, soap_action=servico.acao, soap_versao=servico.soap_versao
        )

        with rastreamento.autorizador(servico.nome, url=url) as span:
            resposta = await self._enviar(transporte, url, envelope, servico, timeout_s)
            rastreamento.anotar_cstat(span, resposta.elemento)
            return resposta

    async def _enviar(
        self,
        transporte: TransporteSOAP,
        url: str,
        envelope: bytes,
        servico: ServicoSoap,
        timeout_s: float | None,
    ) -> RespostaSefaz:
        try:
            bruto = await transporte.enviar(
                url=url, corpo=envelope, timeout_s=timeout_s or self._timeout
            )
        except (TimeoutError, OSError, ConnectionError) as exc:
            raise _falha_de_conexao(str(exc), exc) from exc

        falha = extrair_falha(bruto)
        if falha is not None:
            # Só o código: o texto do Fault pode repetir o pedido (chave com CPF, destinatário, passageiro) e não
            # vai à resposta, ao banco nem ao log. Levantada fora de qualquer `except`, a exceção nasce sem
            # `__cause__` nem `__context__` (`tests/test_fault_sem_texto.py` confere).
            codigo = falha.get("code", "") or ""
            raise ErroSefazDefinitivo(f"SOAP Fault {codigo or 'sem código'}", codigo=codigo)

        try:
            elemento = desenvelopar(bruto, servico)
        except ErroSOAP as exc:
            # Body ausente/HTML de gateway, ou retorno fora do formato do serviço: para o cliente é resposta
            # inesperada, e é transitória — o serviço pode voltar. Nunca sucesso.
            raise ErroTransporte(f"resposta inesperada: {exc}") from exc

        return RespostaSefaz(xml=bruto, elemento=elemento)


class TransporteHTTP:
    """Transporte HTTP com mTLS, para produção.

    Testado contra servidor ASGI local (sem rede, sem certificado real): o que se verifica
    aqui é o **contrato do pedido** — método, `Content-Type`, `SOAPAction` e corpo — e a
    tradução de status para erro transitório.

    O certificado é injetado como caminho de arquivo PKCS#12 convertido em PEM temporário
    pelo chamador; este módulo não lê PFX nem conhece senha (R4).
    """

    def __init__(
        self,
        *,
        cert_pem: str | None = None,
        key_pem: str | None = None,
        cliente: Any = None,
        soap_action: str = "",
        soap_versao: str = "1.2",
        ssl_context: Any = None,
    ) -> None:
        # `cliente` permite injetar um `httpx.AsyncClient` já configurado (teste).
        # `cert_pem`/`key_pem` são **caminhos** de arquivo PEM temporários: o `httpx` recebe
        # `cert=(certfile, keyfile)`. `ssl_context` é a alternativa já montada (o cofre de
        # certificados expõe `CertificadoA1.ssl_context()`), e evita que a camada de API
        # escreva PEM em disco por conta própria.
        self._cert = (cert_pem, key_pem) if cert_pem and key_pem else None
        self._ssl_context = ssl_context
        self._cliente = cliente
        # Os endpoints `.asmx` do SVRS/SEFAZ-SP exigem a `action` do serviço; sem ela respondem
        # HTTP 500 ao mesmo XML que GO aceita. O valor vem do WSDL oficial de cada serviço
        # (`soap12:operation soapAction=...`), nunca de chute.
        self._soap_action = soap_action
        # SOAP 1.2 usa `application/soap+xml` com a action no Content-Type; SOAP 1.1 usa
        # `text/xml` com a action no header `SOAPAction`. Endpoints `.asmx` do SVRS exigem 1.1.
        self._soap_versao = soap_versao

    def para_servico(self, *, soap_action: str, soap_versao: str) -> TransporteHTTP:
        """Cópia com a action e a versão SOAP do serviço; certificado e cliente são os mesmos.

        Não altera o original: o mesmo transporte do tenant atende chamadas a serviços diferentes na
        mesma requisição, e mutar a action no lugar faria a segunda chamada herdar a da primeira.
        """
        copia = copy.copy(self)
        copia._soap_action = soap_action
        copia._soap_versao = soap_versao
        return copia

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        import httpx

        if self._soap_versao == "1.1":
            # SOAP 1.1: `text/xml` e a action vai no header `SOAPAction`. Medido: o SVRS
            # responde "media type is unsupported" a quem manda `application/soap+xml` com
            # envelope 1.1.
            cabecalhos = {
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": f'"{self._soap_action}"',
                "Accept": "text/xml",
            }
        else:
            cabecalhos = {
                "Content-Type": (
                    f'application/soap+xml; charset=utf-8; action="{self._soap_action}"'
                ),
                "Accept": "application/soap+xml",
            }

        try:
            if self._cliente is not None:
                resposta = await self._cliente.post(url, content=corpo, headers=cabecalhos)
            else:
                # Sem cliente injetado o pedido sai para a SEFAZ, o AN ou o webservice municipal de verdade: recusado
                # em teste e com o dublê, salvo para um servidor no loopback (o mTLS medido contra 127.0.0.1).
                exigir_rede_real(
                    "SEFAZ/Ambiente Nacional/webservice municipal por SOAP",
                    destino=url,
                )
                # Com `ssl_context` pronto, o próprio contexto já carrega o certificado de cliente
                # (mTLS) e as raízes de confiança: `verify` recebe o contexto, não o default.
                verificar = self._ssl_context if self._ssl_context is not None else True
                async with httpx.AsyncClient(
                    timeout=timeout_s, cert=self._cert, verify=verificar
                ) as cliente:
                    resposta = await cliente.post(url, content=corpo, headers=cabecalhos)
        except httpx.TransportError as exc:
            # Timeout, conexão recusada e falha de handshake TLS do `httpx` **não** são `OSError`: sem esta
            # tradução escapavam do `ClienteSefaz` e a rota respondia 500 em vez de `AUTORIZADOR_INACESSIVEL`.
            # Só o tipo vai na mensagem: o texto da exceção não acrescenta nada ao cliente da API.
            raise _falha_de_conexao(
                f"falha de conexão com o autorizador ({type(exc).__name__})", exc
            ) from exc

        if resposta.status_code >= 500:
            # 5xx é transitório: o serviço pode voltar. 4xx de gateway também, mas 4xx de
            # contrato é erro nosso — devolvemos o corpo para o erro ficar diagnosticável.
            tipo = (
                ErroTransporteDaEmpresa
                if culpa_de_quem_enviou(resposta.content)
                else ErroTransporte
            )
            raise tipo(f"HTTP {resposta.status_code}")
        if resposta.status_code >= 400 and not e_soap(resposta.content):
            raise ErroTransporteDaEmpresa(f"resposta inesperada: HTTP {resposta.status_code}")

        return resposta.content
