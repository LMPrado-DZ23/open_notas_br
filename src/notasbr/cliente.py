"""Cliente HTTP da API — SDK Python (`notasbr.Cliente`).

Regra de honestidade, igual à do cliente TypeScript: **só existe método para rota que existe**. Método que
sempre levanta erro transfere a mentira para o autocomplete de quem integra.

Sem dependência de runtime: o transporte padrão usa `urllib` da biblioteca padrão. O transporte é injetável
para teste (e para quem quiser plugar outro cliente HTTP), e nenhum teste deste projeto abre socket.

Erro é tipado por **código estável**: o ERP compara `codigo`, nunca a mensagem — mensagem muda com
português, código não.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol

from .rotas import CampoFormulario, Rotas

CODIGO_TIMEOUT: Final = "AUTORIZADOR_INACESSIVEL"


class ErroDeRede(Exception):
    """Não foi possível falar com a API (DNS, conexão, TLS). Transitório por natureza."""


class ErroApi(Exception):
    """Resposta de erro da API, com o `codigo` estável do catálogo preservado."""

    def __init__(
        self,
        *,
        status: int,
        codigo: str | None = None,
        mensagem: str = "",
        proxima_acao: str | None = None,
        retryable: bool | None = None,
        corpo: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(mensagem or f"HTTP {status}")
        self.status = status
        self.codigo = codigo
        self.mensagem = mensagem
        self.proxima_acao = proxima_acao
        self.retryable = status >= 500 if retryable is None else retryable
        self.corpo = corpo or {}


@dataclass(frozen=True, slots=True)
class Resposta:
    """Resposta crua do transporte: status, corpo e cabeçalhos."""

    status: int
    corpo: bytes
    cabecalhos: dict[str, str] = field(default_factory=dict)


class Transporte(Protocol):
    """Contrato mínimo de transporte: recebe método/URL/corpo e devolve `Resposta`."""

    def __call__(
        self,
        metodo: str,
        url: str,
        *,
        corpo: bytes | None,
        cabecalhos: dict[str, str],
        timeout: float,
    ) -> Resposta: ...


def transporte_urllib(
    metodo: str,
    url: str,
    *,
    corpo: bytes | None,
    cabecalhos: dict[str, str],
    timeout: float,
) -> Resposta:
    """Transporte padrão (biblioteca padrão). Erro de rede vira `ErroDeRede`, não `ErroApi`."""
    # Só http(s): `urlopen` aceita `file://` e `ftp://`, e um `base_url` manipulado viraria leitura local.
    if not url.startswith(("http://", "https://")):
        raise ErroDeRede(f"esquema de URL não permitido: {url.split(':', 1)[0]}")
    requisicao = urllib.request.Request(url, data=corpo, headers=cabecalhos, method=metodo)
    try:
        # `nosec B310` na própria chamada (bandit exige na linha do call): o esquema é validado acima,
        # só http/https passam, e `test_esquema_nao_http_e_recusado` prova a recusa de `file://`.
        with urllib.request.urlopen(requisicao, timeout=timeout) as resposta:  # nosec B310
            return Resposta(
                status=resposta.status,
                corpo=resposta.read(),
                cabecalhos={chave.lower(): valor for chave, valor in resposta.headers.items()},
            )
    except urllib.error.HTTPError as exc:
        # Erro HTTP **é** resposta: corpo e código do catálogo vêm dele.
        return Resposta(
            status=exc.code,
            corpo=exc.read(),
            cabecalhos={chave.lower(): valor for chave, valor in exc.headers.items()},
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ErroDeRede(str(exc)) from exc


def _sem_quebra(texto: str, o_que: str) -> str:
    """Recusa CR e LF: numa linha de cabeçalho eles fecham a linha e abrem outra (injeção de cabeçalho)."""
    if "\r" in texto or "\n" in texto:
        raise ValueError(f"{o_que} do formulário não pode ter CR ou LF")
    return texto


def _parametro(texto: str, o_que: str) -> str:
    """Valor entre aspas do `Content-Disposition` (RFC 7578, seção 4.2): a aspa interna vai como `%22`."""
    return _sem_quebra(texto, o_que).replace('"', "%22")


def _multipart(formulario: Mapping[str, CampoFormulario]) -> tuple[bytes, str]:
    """Corpo `multipart/form-data` (RFC 7578) sem dependência: texto como campo, `(nome, bytes, tipo)` como arquivo."""
    fronteira = f"notasbr-{uuid.uuid4().hex}"
    partes: list[bytes] = []
    for campo, valor in formulario.items():
        nome = _parametro(campo, "nome do campo")
        if isinstance(valor, tuple):
            arquivo, conteudo, tipo = valor
            cabecalho = (
                f'Content-Disposition: form-data; name="{nome}"; '
                f'filename="{_parametro(arquivo, "nome do arquivo")}"\r\n'
                f"Content-Type: {_sem_quebra(tipo, 'tipo do arquivo')}\r\n\r\n"
            )
        else:
            cabecalho = f'Content-Disposition: form-data; name="{nome}"\r\n\r\n'
            conteudo = valor.encode("utf-8")
        partes.append(f"--{fronteira}\r\n{cabecalho}".encode() + conteudo + b"\r\n")
    corpo = b"".join(partes) + f"--{fronteira}--\r\n".encode()
    return corpo, f"multipart/form-data; boundary={fronteira}"


class Cliente:
    """Cliente da API fiscal.

    O `base_url` inclui o `/v1` se você quiser encurtar os caminhos? Não: os métodos montam `/v1/...`. Passe
    só a origem (`https://api.exemplo.com`).
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 30.0,
        transporte: Transporte = transporte_urllib,
    ) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("base_url precisa começar com http:// ou https://")
        if not api_key:
            raise ValueError("api_key é obrigatória")
        # Barra final duplicaria em todo caminho ("//v1/nfe").
        self._base = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._transporte = transporte
        #: Um método por rota pública, gerado do OpenAPI (`scripts.gerar_sdk_rotas`). Os métodos escritos à mão
        #: abaixo continuam sendo a porta recomendada; `rotas` garante que nenhuma rota fique sem chamada.
        self.rotas = Rotas(self._chamar_rota)

    # --- infraestrutura -------------------------------------------------------------------------

    def _pedir(
        self,
        metodo: str,
        caminho: str,
        *,
        consulta: Mapping[str, Any] | None = None,
        corpo: Any = None,
        formulario: Mapping[str, CampoFormulario] | None = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Resposta:
        """Envia o pedido e devolve a resposta crua; status de erro vira `ErroApi`."""
        filtrada = {nome: valor for nome, valor in (consulta or {}).items() if valor is not None}
        sufixo = f"?{urllib.parse.urlencode(filtrada, doseq=True)}" if filtrada else ""
        enviados = {"X-API-Key": self._api_key, "Accept": "application/json"}
        dados: bytes | None = None
        if formulario is not None:
            dados, enviados["Content-Type"] = _multipart(formulario)
        elif corpo is not None:
            dados = json.dumps(corpo).encode("utf-8")
            enviados["Content-Type"] = "application/json"
        if idempotency_key is not None:
            enviados["Idempotency-Key"] = idempotency_key
        enviados.update(cabecalhos or {})

        resposta = self._transporte(
            metodo,
            f"{self._base}{caminho}{sufixo}",
            corpo=dados,
            cabecalhos=enviados,
            timeout=self._timeout,
        )
        if resposta.status >= 400:
            raise self._erro(resposta)
        return resposta

    def _chamar_rota(
        self,
        metodo: str,
        caminho: str,
        *,
        consulta: Mapping[str, Any] | None = None,
        corpo: Any = None,
        formulario: Mapping[str, CampoFormulario] | None = None,
        idempotency_key: str | None = None,
        cabecalhos: Mapping[str, str] | None = None,
    ) -> Any:
        """Executa uma chamada de `rotas` e devolve JSON, `bytes` (PDF, XML, texto) ou `None` (204)."""
        resposta = self._pedir(
            metodo,
            caminho,
            consulta=consulta,
            corpo=corpo,
            formulario=formulario,
            idempotency_key=idempotency_key,
            cabecalhos=cabecalhos,
        )
        if resposta.status == 204 or not resposta.corpo:
            return None
        if "json" in resposta.cabecalhos.get("content-type", ""):
            return self._decodificar(resposta)
        return resposta.corpo

    @staticmethod
    def _erro(resposta: Resposta) -> ErroApi:
        try:
            problema = json.loads(resposta.corpo.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            problema = {}
        if not isinstance(problema, dict):
            problema = {}
        return ErroApi(
            status=resposta.status,
            codigo=problema.get("codigo"),
            mensagem=problema.get("detail") or problema.get("title") or "",
            proxima_acao=problema.get("proxima_acao"),
            retryable=problema.get("retryable"),
            corpo=problema,
        )

    @staticmethod
    def _decodificar(resposta: Resposta) -> Any:
        """JSON da resposta; corpo que não é JSON é `ErroDeRede`, nunca `JSONDecodeError` solto."""
        try:
            return json.loads(resposta.corpo.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ErroDeRede(f"resposta não é JSON: {exc}") from exc

    def _json(self, resposta: Resposta) -> dict[str, Any]:
        dados = self._decodificar(resposta)
        if not isinstance(dados, dict):
            raise ErroDeRede("resposta JSON não é um objeto")
        return dados

    # --- catálogo de erros ----------------------------------------------------------------------

    def catalogo_erros(self, origem: str | None = None) -> list[dict[str, Any]]:
        """`GET /v1/erros` — códigos com causa (`mensagem`) e ação (`proxima_acao`).

        `origem` filtra por SEFAZ, MUNICIPIO, VALIDACAO ou INTERNO.
        """
        sufixo = f"?origem={origem}" if origem else ""
        dados = self._decodificar(self._pedir("GET", f"/v1/erros{sufixo}"))
        if not isinstance(dados, list):
            raise ErroDeRede("a API respondeu sem lista de erros")
        return [dict(item) for item in dados]

    def erro(self, codigo: str) -> dict[str, Any]:
        """`GET /v1/erros/{codigo}` — detalhe de um código do catálogo."""
        return self._json(self._pedir("GET", f"/v1/erros/{codigo}"))

    # --- cadastro -------------------------------------------------------------------------------

    def roteiro_credenciamento(self, uf: str, documento: str = "55") -> dict[str, Any]:
        """`GET /v1/cadastro/credenciamento/{uf}` — passo a passo da UF para um documento.

        `conferido: false` significa roteiro **genérico**: a tela deve avisar que o procedimento da UF não foi
        confirmado. `exige_acao_da_software_house: true` (PR, SC e PA) significa que a ação é da software house,
        não do cliente.
        """
        return self._json(
            self._pedir("GET", f"/v1/cadastro/credenciamento/{uf}?documento={documento}")
        )

    def ufs_credenciamento(self) -> list[dict[str, Any]]:
        """`GET /v1/cadastro/credenciamento` — UFs com roteiro próprio e estado de cada uma."""
        dados = self._decodificar(self._pedir("GET", "/v1/cadastro/credenciamento"))
        if not isinstance(dados, list):
            raise ErroDeRede("a API respondeu sem lista de UFs")
        return [dict(item) for item in dados]

    def cobertura_nfse(self) -> dict[str, Any]:
        """`GET /v1/cadastro/nfse/cobertura` — quantos municípios o padrão nacional atende."""
        return self._json(self._pedir("GET", "/v1/cadastro/nfse/cobertura"))

    def municipios_nfse(self, uf: str, limite: int = 50) -> list[dict[str, Any]]:
        """`GET /v1/cadastro/nfse/municipios` — municípios da UF, priorizados por adesão e população."""
        dados = self._decodificar(
            self._pedir("GET", f"/v1/cadastro/nfse/municipios?uf={uf}&limite={limite}")
        )
        if not isinstance(dados, list):
            raise ErroDeRede("a API respondeu sem lista de municípios")
        return [dict(item) for item in dados]

    # --- tributário -----------------------------------------------------------------------------

    def calcular_tributo(
        self, tributo: str, base: str | float, aliquota: str | float
    ) -> dict[str, Any]:
        """`POST /v1/tributario/calcular` — aritmética com memória de cálculo.

        `aliquota` é **percentual**: `18` significa 18%. A resposta traz `modo` e `fonte_*`: quem audita vê o
        critério de arredondamento sem ler código.
        """
        return self._json(
            self._pedir(
                "POST",
                "/v1/tributario/calcular",
                corpo={"tributo": tributo, "base": str(base), "aliquota": str(aliquota)},
            )
        )

    def consultar_dfe(
        self,
        *,
        ult_nsu: str | None = None,
        nsu: str | None = None,
        chave: str | None = None,
        ambiente: str = "2",
    ) -> dict[str, Any]:
        """`POST /v1/nfe/dfe/consultar` — consulta o Ambiente Nacional e grava o que voltou.

        Informe **um** modo: `ult_nsu` (distNSU), `nsu` (consNSU) ou `chave` (consChNFe). A resposta traz `cstat`,
        `lacunas` e `consumo_indevido`; quando `consumo_indevido` é verdadeiro, **não repita agora** — é o que
        agrava o bloqueio.
        """
        corpo: dict[str, Any] = {"ambiente": ambiente}
        if ult_nsu is not None:
            corpo["ult_nsu"] = ult_nsu
        if nsu is not None:
            corpo["nsu"] = nsu
        if chave is not None:
            corpo["chave"] = chave
        return self._json(self._pedir("POST", "/v1/nfe/dfe/consultar", corpo=corpo))

    def manifestar(
        self,
        chave: str,
        *,
        tipo: str,
        justificativa: str | None = None,
        ambiente: str = "2",
        registrar_nova_sequencia: bool = False,
    ) -> dict[str, Any]:
        """`POST /v1/nfe/{chave}/manifestar` — manifestação do destinatário.

        `tipo`: `210200` confirmação, `210210` ciência, `210220` desconhecimento, `210240` não realizada.
        **Atenção:** ciência é **210210** (o XSD oficial é a fonte); `justificativa` é obrigatória só em 210240
        e opcional em 210220. `registrar_nova_sequencia` é decisão declarada, só com o tipo em 573: gasta a segunda e última
        sequência dele.
        """
        corpo: dict[str, Any] = {"tipo": tipo, "ambiente": ambiente}
        if justificativa is not None:
            corpo["justificativa"] = justificativa
        if registrar_nova_sequencia:
            corpo["registrar_nova_sequencia"] = True
        return self._json(self._pedir("POST", f"/v1/nfe/{chave}/manifestar", corpo=corpo))

    def manifestacoes(self, chave: str, *, ambiente: str | None = None) -> dict[str, Any]:
        """`GET /v1/nfe/{chave}/manifestacoes` — histórico do que já foi registrado, com o ambiente de cada item."""
        sufixo = "" if ambiente is None else f"?ambiente={ambiente}"
        return self._json(self._pedir("GET", f"/v1/nfe/{chave}/manifestacoes{sufixo}"))

    def evento_rtc(self, chave: str, **dados: Any) -> dict[str, Any]:
        """`POST /v1/nfe/{chave}/eventos-rtc` — evento da reforma (IBS/CBS) na nota já emitida.

        `tipo`: `112110` efetivo pagamento, `112120` importação ALC/ZFM, `112130` perecimento no transporte,
        `112140` fornecimento não realizado, `112150` nova previsão de entrega. Em `112120`/`112130`/`112140`
        o leiaute exige `numero_item`, `quantidade` e `unidade`.
        """
        return self._json(self._pedir("POST", f"/v1/nfe/{chave}/eventos-rtc", corpo=dict(dados)))

    def eventos_rtc(self, chave: str) -> dict[str, Any]:
        """`GET /v1/nfe/{chave}/eventos-rtc` — histórico dos eventos da reforma registrados."""
        return self._json(self._pedir("GET", f"/v1/nfe/{chave}/eventos-rtc"))

    def recebidos_dfe(self, *, limite: int = 20) -> dict[str, Any]:
        """`GET /v1/nfe/dfe/recebidos` — documentos recebidos por distribuição DF-e.

        O `xml` volta **descomprimido**, pronto para leitura; o `schema` diz se é resumo (`resNFe`), nota
        inteira (`procNFe`) ou evento (`resEvento`).
        """
        return self._json(self._pedir("GET", f"/v1/nfe/dfe/recebidos?limite={limite}"))

    def controle_dfe(self) -> dict[str, Any]:
        """`GET /v1/nfe/dfe/controle` — último NSU e **lacunas** a fechar antes de confiar na lista."""
        return self._json(self._pedir("GET", "/v1/nfe/dfe/controle"))

    def simular_documento(
        self,
        *,
        itens: list[dict[str, object]],
        tributos: list[dict[str, object]],
    ) -> dict[str, Any]:
        """`POST /v1/tributario/simular` — prévia item a item com memória, antes de emitir.

        `tributos` traz `tributo` e `aliquota` **informados por você**: o motor não define alíquota. A resposta
        devolve valor por item, total de tributos e o critério de arredondamento aplicado.
        """
        return self._json(
            self._pedir(
                "POST",
                "/v1/tributario/simular",
                corpo={"itens": itens, "tributos": tributos},
            )
        )

    def previa_simples(
        self,
        *,
        anexo: str,
        competencia: str,
        rbt12: str,
        receita_mes: str,
    ) -> dict[str, Any]:
        """`POST /v1/tributario/simples/previa` — Simples Nacional pela tabela oficial da LC 123.

        Valores em **texto decimal** (`"300000.00"`), nunca float. Devolve valor do mês, partilha por tributo,
        memória (`passos`), versão da regra, vigência e fontes com sha256. Combinação sem regra extraída
        volta 422 `SIMPLES_NAO_SUPORTADO`; competência fora da tabela, `SIMPLES_SEM_TABELA_VIGENTE`.
        """
        return self._json(
            self._pedir(
                "POST",
                "/v1/tributario/simples/previa",
                corpo={
                    "anexo": anexo,
                    "competencia": competencia,
                    "rbt12": rbt12,
                    "receita_mes": receita_mes,
                },
            )
        )

    def apurar_simples(self, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/tributario/simples/apuracao` — o mês do Simples com a receita segregada.

        Vai o mês (receita por estabelecimento, atividade e qualificação de cada tributo) e o histórico mensal de
        receita e folha, em **texto decimal**. Volta o valor por tributo e parcela, com Fator R, sublimite, limite,
        memória e fontes. Sem a folha que o Fator R pede, `situacao` é `pendente` e os totais são nulos, nunca zero.
        """
        return self._json(self._pedir("POST", "/v1/tributario/simples/apuracao", corpo=pedido))

    def calcular_por_regime(self, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/tributario/regime/calcular` — tributos do item por regime (Presumido, Real, Simples e MEI).

        Valores e alíquotas em **texto decimal** (alíquota em percentual: `"18"` = 18%). Cada tributo volta
        `calculado` (com memória, fundamento e fontes) ou `pendente` (com `motivo` e `fonte_faltante`), nunca
        zero no lugar do dado que falta. No Simples Nacional a rota calcula o que fica fora do DAS: ICMS-ST do
        substituto, FCP-ST, DIFAL na entrada de outra UF, IBS e CBS. No MEI, o DIFAL na entrada, com o FCP do
        destino. Voltam 422 `TRIBUTO_NAO_SUPORTADO` o tributo que o regime recolhe no DAS (ICMS, IPI, PIS,
        COFINS e ISS) e, no MEI, também ICMS-ST e FCP pedido fora do DIFAL.
        """
        return self._json(self._pedir("POST", "/v1/tributario/regime/calcular", corpo=pedido))

    def tributos_da_venda(self, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/tributario/venda/calcular` — tributos da venda inteira, prontos para o pedido da `/v2`.

        Vai a venda com a classificação que a loja já tem (NCM, CFOP, CSOSN ou CST). Em `v2` voltam `emitente`, `itens`,
        `total` e `calculo` para juntar ao pedido, e `total_a_pagar_cents` diz quanto o pagamento tem de fechar. Dado que
        falta deixa a `situacao` em `pendente`, com o campo exato e `v2` nulo, nunca zero no lugar.
        """
        return self._json(self._pedir("POST", "/v1/tributario/venda/calcular", corpo=pedido))

    def tributos_da_devolucao(self, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/tributario/devolucao/calcular` — a parte devolvida de uma nota, pelos valores dela.

        Cada item leva o `original` como foi no pedido da `/v2`, o que volta agora (`devolvida_dec`) e o que já voltou
        (`ja_devolvida_dec`). O controle do que já voltou é de quem chama: a soma das devoluções fecha a nota original no
        centavo.
        """
        return self._json(self._pedir("POST", "/v1/tributario/devolucao/calcular", corpo=pedido))

    def codigos_fiscais(self, grupo: str, tag: str = "CST") -> dict[str, Any]:
        """`GET /v1/tributario/codigos/{grupo}` — códigos oficiais daquele grupo."""
        return self._json(self._pedir("GET", f"/v1/tributario/codigos/{grupo}?tag={tag}"))

    def grupos_fiscais(self, tag: str = "CST") -> list[str]:
        """`GET /v1/tributario/grupos` — grupos de código disponíveis.

        A rota devolve **lista**, não objeto: por isso não passa por `_json` (que exige dicionário).
        """
        resposta = self._pedir("GET", f"/v1/tributario/grupos?tag={tag}")
        dados = self._decodificar(resposta)
        if not isinstance(dados, list):
            raise ErroDeRede("a API respondeu sem lista de grupos")
        return [str(item) for item in dados]

    # --- NF-e -----------------------------------------------------------------------------------
    def listar_documentos(
        self,
        *,
        limite: int = 20,
        cursor: str | None = None,
        apenas_autorizados: bool = False,
    ) -> dict[str, Any]:
        """`GET /v1/nfe/documentos` — notas do tenant, da mais recente para a mais antiga.

        Paginação por `cursor` (não por `offset`): com emissão chegando, `offset` repete e pula documento.
        Passe `dados["proxima_pagina"]` de volta em `cursor` para a página seguinte.
        """
        consulta = f"limite={limite}"
        if cursor:
            consulta += f"&cursor={cursor}"
        if apenas_autorizados:
            consulta += "&apenas_autorizados=true"
        return self._json(self._pedir("GET", f"/v1/nfe/documentos?{consulta}"))

    def gerar_nfe(self, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/nfe/gerar` — XML assinado, **sem** transmissão."""
        return self._json(self._pedir("POST", "/v1/nfe/gerar", corpo=pedido))

    def emitir_nfe(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/nfe/emitir` — transmite.

        A chave de idempotência é obrigatória e é o **único** retry seguro: repetir a mesma chave com o **mesmo
        pedido** devolve o mesmo documento (`ja_existia: True`) em vez de criar outro. A mesma chave com outro
        pedido, ou usada por outro tipo de documento, é `ErroApi` 409 `IDEMPOTENCIA_CONFLITO` (nada é emitido):
        uma venda nova precisa de chave nova.
        """
        if not idempotency_key:
            raise ValueError("idempotency_key é obrigatória: é o que impede emissão duplicada")
        resposta = self._pedir(
            "POST",
            "/v1/nfe/emitir",
            corpo=pedido,
            cabecalhos={"Idempotency-Key": idempotency_key},
        )
        return self._json(resposta)

    def _emitir_servico(
        self, documento: str, pedido: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError("idempotency_key é obrigatória: é o que impede emissão duplicada")
        resposta = self._pedir(
            "POST",
            f"/v1/{documento}/emitir",
            corpo=pedido,
            cabecalhos={"Idempotency-Key": idempotency_key},
        )
        return self._json(resposta)

    def emitir_nfcom(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/nfcom/emitir` — transmite. A mesma chave com o mesmo corpo devolve o mesmo documento
        (`ja_existia: True`); com outro corpo, `409 IDEMPOTENCIA_CONFLITO`."""
        return self._emitir_servico("nfcom", pedido, idempotency_key)

    def emitir_nfag(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/nfag/emitir` — transmite; chave de idempotência como em `emitir_nfcom`."""
        return self._emitir_servico("nfag", pedido, idempotency_key)

    def emitir_nfgas(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/nfgas/emitir` — transmite; chave de idempotência como em `emitir_nfcom`."""
        return self._emitir_servico("nfgas", pedido, idempotency_key)

    def status_nfe(self, uf: str, ambiente: str = "2") -> dict[str, Any]:
        """`GET /v1/nfe/status`. `cStat 107` **não** é autorização de documento."""
        return self._json(self._pedir("GET", f"/v1/nfe/status?uf={uf}&ambiente={ambiente}"))

    def situacao_nfe(self, chave: str, uf: str) -> dict[str, Any]:
        """`GET /v1/nfe/{chave}/situacao` — não altera nada."""
        return self._json(self._pedir("GET", f"/v1/nfe/{chave}/situacao?uf={uf}"))

    def reconciliar_nfe(self, chave: str, uf: str) -> dict[str, Any]:
        """`POST /v1/nfe/{chave}/reconciliar` — resolve `SEM_CONF` antes de reenviar."""
        return self._json(self._pedir("POST", f"/v1/nfe/{chave}/reconciliar?uf={uf}"))

    def consultar_recibo(self, recibo: str, uf: str, *, modelo: str = "55") -> dict[str, Any]:
        """`POST /v1/nfe/recibos/{recibo}` — desfecho do lote assíncrono (`105`).

        `modelo="65"` consulta o recibo da NFC-e emitida com `sincrono=false`.
        """
        sufixo = "" if modelo == "55" else f"&modelo={modelo}"
        return self._json(self._pedir("POST", f"/v1/nfe/recibos/{recibo}?uf={uf}{sufixo}"))

    def cancelar_nfe(self, chave: str, justificativa: str) -> dict[str, Any]:
        """`POST /v1/nfe/{chave}/cancelar` — evento 110111 (MOC §4.9.1).

        `cStat 573` volta com `ja_estava_registrado: true`: o autorizador diz que o cancelamento já consta. A nota
        só está cancelada com `cancelamento_a_confirmar: false` (a consulta de situação trouxe a prova do evento);
        com `true`, repita o pedido para consultar de novo.
        """
        return self._json(
            self._pedir(
                "POST",
                f"/v1/nfe/{chave}/cancelar",
                corpo={"justificativa": justificativa},
            )
        )

    def carta_correcao_nfe(self, chave: str, correcao: str) -> dict[str, Any]:
        """`POST /v1/nfe/{chave}/carta-correcao` — evento 110110 (MOC §4.10.1)."""
        return self._json(
            self._pedir(
                "POST",
                f"/v1/nfe/{chave}/carta-correcao",
                corpo={"correcao": correcao},
            )
        )

    def inutilizar_numeracao(self, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/nfe/inutilizacao` — inutiliza faixa de numeração (transmite).

        `homologada` só é `true` com `cStat 102`. `256` significa que a faixa já estava inutilizada: o
        autorizador confirma o fato, mas não há homologação nova.
        """
        return self._json(self._pedir("POST", "/v1/nfe/inutilizacao", corpo=pedido))

    def danfe_nfe(self, chave: str) -> bytes:
        """`GET /v1/nfe/{chave}/danfe` — PDF (só documento autorizado)."""
        resposta = self._pedir("GET", f"/v1/nfe/{chave}/danfe")
        if not resposta.corpo.startswith(b"%PDF"):
            raise ErroDeRede("a API respondeu sem PDF")
        return resposta.corpo

    # --- NF3e (modelo 66) -------------------------------------------------------------------------

    def emitir_nf3e(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/nf3e/emitir` — numera, assina e transmite a NF3e (`NF3eEmissaoIn`).

        A chave de idempotência é obrigatória: repetir a mesma chave devolve a NF3e já gravada, sem novo envio.
        """
        if not idempotency_key:
            raise ValueError("idempotency_key é obrigatória: é o que impede emissão duplicada")
        resposta = self._pedir(
            "POST",
            "/v1/nf3e/emitir",
            corpo=pedido,
            cabecalhos={"Idempotency-Key": idempotency_key},
        )
        return self._json(resposta)

    def obter_nf3e(self, chave: str) -> dict[str, Any]:
        """`GET /v1/nf3e/{chave}` — situação da NF3e gravada, com os eventos."""
        return self._json(self._pedir("GET", f"/v1/nf3e/{chave}"))

    def xml_nf3e(self, chave: str) -> bytes:
        """`GET /v1/nf3e/{chave}/xml` — `nf3eProc` guardado (ou o assinado, sem autorização)."""
        resposta = self._pedir("GET", f"/v1/nf3e/{chave}/xml")
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    def danf3e(self, chave: str) -> bytes:
        """`GET /v1/nf3e/{chave}/pdf` — DANF3E gerado do XML guardado."""
        resposta = self._pedir("GET", f"/v1/nf3e/{chave}/pdf")
        if not resposta.corpo.startswith(b"%PDF"):
            raise ErroDeRede("a API respondeu sem PDF")
        return resposta.corpo

    def consultar_nf3e(self, chave: str) -> dict[str, Any]:
        """`POST /v1/nf3e/{chave}/consultar` — pergunta ao autorizador e grava o veredito com prova; nunca reenvia."""
        return self._json(self._pedir("POST", f"/v1/nf3e/{chave}/consultar"))

    def cancelar_nf3e(self, chave: str, justificativa: str) -> dict[str, Any]:
        """`POST /v1/nf3e/{chave}/cancelar` — evento 110111."""
        return self._json(
            self._pedir(
                "POST", f"/v1/nf3e/{chave}/cancelar", corpo={"justificativa": justificativa}
            )
        )

    # --- DC-e (modelo 99) -------------------------------------------------------------------------

    def gerar_dce(self, pedido: dict[str, Any]) -> bytes:
        """`POST /v1/dce` — gera e assina a DC-e em homologação (`DCeIn`), sem transmitir; devolve o XML."""
        return self._xml_da_resposta(self._pedir("POST", "/v1/dce", corpo=pedido))

    def emitir_dce(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/dce/emitir` — numera, assina e transmite a DC-e (`DCeEmitirIn`).

        A chave de idempotência é obrigatória: repetir a mesma chave devolve a DC-e já gravada, sem novo envio.
        """
        if not idempotency_key:
            raise ValueError("idempotency_key é obrigatória: é o que impede emissão duplicada")
        resposta = self._pedir(
            "POST",
            "/v1/dce/emitir",
            corpo=pedido,
            cabecalhos={"Idempotency-Key": idempotency_key},
        )
        return self._json(resposta)

    def status_dce(self, uf: str, ambiente: str = "homologacao") -> dict[str, Any]:
        """`GET /v1/dce/status` — serviço do Ambiente Nacional da DCe para a UF."""
        consulta = urllib.parse.urlencode({"uf": uf, "ambiente": ambiente})
        return self._json(self._pedir("GET", f"/v1/dce/status?{consulta}"))

    def obter_dce(self, chave: str) -> dict[str, Any]:
        """`GET /v1/dce/{chave}` — situação da DC-e gravada, sem ir ao autorizador."""
        return self._json(self._pedir("GET", f"/v1/dce/{chave}"))

    def xml_dce(self, chave: str) -> bytes:
        """`GET /v1/dce/{chave}/xml` — `dceProc` guardado (409 sem autorização)."""
        return self._xml_da_resposta(self._pedir("GET", f"/v1/dce/{chave}/xml"))

    def dace(self, chave: str, modelo: str = "completa") -> bytes:
        """`GET /v1/dce/{chave}/dace` — DACE `completa` ou `resumida`, gerada do XML guardado."""
        consulta = urllib.parse.urlencode({"modelo": modelo})
        resposta = self._pedir("GET", f"/v1/dce/{chave}/dace?{consulta}")
        if not resposta.corpo.startswith(b"%PDF"):
            raise ErroDeRede("a API respondeu sem PDF")
        return resposta.corpo

    def consultar_dce(self, chave: str) -> dict[str, Any]:
        """`POST /v1/dce/{chave}/consultar` — pergunta ao autorizador e grava o veredito com prova; nunca reenvia."""
        return self._json(self._pedir("POST", f"/v1/dce/{chave}/consultar"))

    def cancelar_dce(self, chave: str, justificativa: str) -> dict[str, Any]:
        """`POST /v1/dce/{chave}/cancelar` — evento 110111; `aceito` só com o `procEventoDCe` gravado."""
        return self._json(
            self._pedir("POST", f"/v1/dce/{chave}/cancelar", corpo={"justificativa": justificativa})
        )

    @staticmethod
    def _xml_da_resposta(resposta: Resposta) -> bytes:
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    # --- NFC-e (modelo 65) ------------------------------------------------------------------------

    def gerar_nfce(self, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/nfce/gerar` — XML assinado da NFC-e, **sem** transmissão.

        O pedido é o `PedidoNfceIn`: os campos da NF-e mais `url_qrcode` e `url_consulta`.
        """
        return self._json(self._pedir("POST", "/v1/nfce/gerar", corpo=pedido))

    def emitir_nfce(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/nfce/emitir` — transmite a NFC-e.

        Mesma regra da NF-e: a chave de idempotência é obrigatória e é o único retry seguro; com outro pedido (ou
        outro tipo de documento) a mesma chave é `ErroApi` 409 `IDEMPOTENCIA_CONFLITO`.
        Em contingência offline o pedido precisa de `tipo_emissao="9"` e do grupo `contingencia`; o QR Code
        off-line é assinado pelo motor (`assinatura_qrcode` é obsoleto e ignorado).
        """
        if not idempotency_key:
            raise ValueError("idempotency_key é obrigatória: é o que impede emissão duplicada")
        resposta = self._pedir(
            "POST",
            "/v1/nfce/emitir",
            corpo=pedido,
            cabecalhos={"Idempotency-Key": idempotency_key},
        )
        return self._json(resposta)

    def situacao_nfce(self, chave: str, uf: str) -> dict[str, Any]:
        """`GET /v1/nfce/{chave}/situacao` — o que a SEFAZ responde (não altera nada)."""
        return self._json(self._pedir("GET", f"/v1/nfce/{chave}/situacao?uf={uf}"))

    def reconciliar_nfce(self, chave: str, uf: str) -> dict[str, Any]:
        """`POST /v1/nfce/{chave}/reconciliar` — resolve documento sem confirmação."""
        return self._json(self._pedir("POST", f"/v1/nfce/{chave}/reconciliar?uf={uf}"))

    def enfileirar_cancelamento_nfce(self, chave: str, justificativa: str) -> dict[str, Any]:
        """`POST /v1/nfce/{chave}/cancelamento` — transmite o evento 110111 (desde 15/12/2026).

        O nome ficou por compatibilidade: a rota grava a intenção e transmite. `autorizada` e
        `registrado` só ficam verdadeiros com o evento registrado e a prova gravada;
        `cancelamento_a_confirmar` diz que o autorizador respondeu 573 sem a prova (repita o pedido).
        """
        return self._json(
            self._pedir(
                "POST",
                f"/v1/nfce/{chave}/cancelamento",
                corpo={"justificativa": justificativa},
            )
        )

    def cancelar_nfce_por_substituicao(
        self, chave: str, justificativa: str, chave_substituta: str
    ) -> dict[str, Any]:
        """`POST /v1/nfce/{chave}/cancelamento-substituicao` — evento 110112 (NT 2018.004), transmitido.

        `chave_substituta` é a NFC-e emitida em contingência off-line para a mesma operação, já autorizada. Repetir o
        pedido devolve o evento já registrado (`ja_estava_registrado: true`), sem novo envio.
        """
        return self._json(
            self._pedir(
                "POST",
                f"/v1/nfce/{chave}/cancelamento-substituicao",
                corpo={"justificativa": justificativa, "chave_substituta": chave_substituta},
            )
        )

    def servicos_epec_nfce(self) -> list[dict[str, Any]]:
        """`GET /v1/nfce/epec/servicos` — serviços do EPEC da NFC-e (SEFAZ-SP): endereço da fonte e pendências.

        Não consulta a SEFAZ: diz se o motor pode usar cada serviço e, se não, por quê.
        """
        dados = self._decodificar(self._pedir("GET", "/v1/nfce/epec/servicos"))
        if not isinstance(dados, list):
            raise ErroDeRede("a API respondeu sem a lista de serviços do EPEC")
        return [dict(item) for item in dados]

    def consultar_cancelamento_nfce(self, chave: str) -> dict[str, Any]:
        """`GET /v1/nfce/{chave}/cancelamento` — o cancelamento pedido, com o último `cStat` do evento."""
        return self._json(self._pedir("GET", f"/v1/nfce/{chave}/cancelamento"))

    def preparar_cancelamento_nfce(self, chave: str) -> dict[str, Any]:
        """Prepara e assina localmente o evento 110111; não transmite nem autoriza."""
        return self._json(self._pedir("POST", f"/v1/nfce/{chave}/cancelamento/preparar"))

    def simular_cancelamento_nfce(
        self, chave: str, cstat: str, motivo: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/nfce/{chave}/cancelamento/simular` — retorno **sintético**.

        Nunca marca o documento como cancelado nem prova cancelamento fiscal.
        """
        return self._json(
            self._pedir(
                "POST",
                f"/v1/nfce/{chave}/cancelamento/simular",
                corpo={"cstat": cstat, "motivo": motivo},
            )
        )

    def regularizar_nfce(self, chave: str, uf: str) -> dict[str, Any]:
        """`POST /v1/nfce/{chave}/regularizacao` — regulariza agora a NFC-e off-line, pelo caminho do worker.

        Transmite com a mesma chave (respeita a reserva e a espera; consulta antes de reenviar o que ficou sem
        desfecho). `status`: `pending`, `processing`, `rejected` ou `authorized`.
        """
        return self._json(self._pedir("POST", f"/v1/nfce/{chave}/regularizacao?uf={uf}"))

    def consultar_regularizacao_nfce(self, chave: str) -> dict[str, Any]:
        """`GET /v1/nfce/{chave}/regularizacao` — estado da regularização (a linha que o worker atualiza)."""
        return self._json(self._pedir("GET", f"/v1/nfce/{chave}/regularizacao"))

    def enfileirar_recibo_nfce(self, chave: str, recibo: str) -> dict[str, Any]:
        """`POST /v1/nfce/{chave}/recibo` — vincula o `nRec` persistido à NFC-e."""
        return self._json(self._pedir("POST", f"/v1/nfce/{chave}/recibo", corpo={"recibo": recibo}))

    def consultar_recibo_nfce(self, chave: str) -> dict[str, Any]:
        """`GET /v1/nfce/{chave}/recibo` — estado local da consulta de recibo."""
        return self._json(self._pedir("GET", f"/v1/nfce/{chave}/recibo"))

    def simular_recibo_nfce(
        self, chave: str, cstat: str, motivo: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/nfce/{chave}/recibo/simular` — retorno sintético, sem autorização fiscal."""
        return self._json(
            self._pedir(
                "POST",
                f"/v1/nfce/{chave}/recibo/simular",
                corpo={"cstat": cstat, "motivo": motivo},
            )
        )

    def simular_regularizacao_nfce(
        self, chave: str, cstat: str, motivo: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/nfce/{chave}/regularizacao/simular` — retorno sintético, sem transmissão."""
        return self._json(
            self._pedir(
                "POST",
                f"/v1/nfce/{chave}/regularizacao/simular",
                corpo={"cstat": cstat, "motivo": motivo},
            )
        )

    # --- CT-e (57) e MDF-e (58) -------------------------------------------------------------------

    def consultar_transporte(
        self, documento: str, chave: str, uf: str, ambiente: str = "2"
    ) -> dict[str, Any]:
        """`GET /v1/transportes/consulta` — consulta por chave e reconcilia o documento."""
        return self._json(
            self._pedir(
                "GET",
                f"/v1/transportes/consulta?documento={documento}&chave={chave}"
                f"&uf={uf}&ambiente={ambiente}",
            )
        )

    @staticmethod
    def _chave_de_idempotencia(chave: str | None, *, obrigatoria: bool) -> dict[str, str] | None:
        """Cabeçalho `Idempotency-Key` das rotas de transporte; obrigatório só no CT-e Simplificado (rota nova)."""
        if not chave:
            if obrigatoria:
                raise ValueError(
                    "idempotency_key é obrigatória: é o que impede documento e número em duplicidade"
                )
            return None
        return {"Idempotency-Key": chave}

    def gerar_cte(self, pedido: dict[str, Any], idempotency_key: str | None = None) -> bytes:
        """`POST /v1/transportes/cte` — XML do CT-e assinado (`application/xml`), **sem** transmissão.

        `idempotency_key` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número.
        """
        resposta = self._pedir(
            "POST",
            "/v1/transportes/cte",
            corpo=pedido,
            cabecalhos=self._chave_de_idempotencia(idempotency_key, obrigatoria=False),
        )
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    def gerar_mdfe(self, pedido: dict[str, Any], idempotency_key: str | None = None) -> bytes:
        """`POST /v1/transportes/mdfe` — XML do MDF-e assinado (`application/xml`), **sem** transmissão. `idempotency_key` é opcional."""
        resposta = self._pedir(
            "POST",
            "/v1/transportes/mdfe",
            corpo=pedido,
            cabecalhos=self._chave_de_idempotencia(idempotency_key, obrigatoria=False),
        )
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    def emitir_cte(
        self, pedido: dict[str, Any], idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/transportes/cte/emitir` — transmite o CT-e (`CTeTransmissaoIn`).

        `idempotency_key` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo envio;
        com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
        """
        return self._json(
            self._pedir(
                "POST",
                "/v1/transportes/cte/emitir",
                corpo=pedido,
                cabecalhos=self._chave_de_idempotencia(idempotency_key, obrigatoria=False),
            )
        )

    def emitir_mdfe(
        self, pedido: dict[str, Any], idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/transportes/mdfe/emitir` — transmite o MDF-e (`MDFeTransmissaoIn`).

        O corpo exige `tipo_emitente` ("1" prestador com `descargas[].chaves_cte`, "2" carga própria ou "3" CT-e
        globalizado com `chaves_nfe`). SOAP Fault do autorizador é 502 `AUTORIZADOR_RECUSOU`, não retentável.
        """
        return self._json(
            self._pedir(
                "POST",
                "/v1/transportes/mdfe/emitir",
                corpo=pedido,
                cabecalhos=self._chave_de_idempotencia(idempotency_key, obrigatoria=False),
            )
        )

    def gerar_cte_simplificado(self, pedido: dict[str, Any], idempotency_key: str) -> bytes:
        """`POST /v1/transportes/cte-simplificado` — XML do CT-e Simplificado (`CTeSimp`) assinado, **sem** transmissão.

        `idempotency_key` é obrigatória (rota nova): a mesma chave com o mesmo corpo devolve o mesmo XML.
        """
        resposta = self._pedir(
            "POST",
            "/v1/transportes/cte-simplificado",
            corpo=pedido,
            cabecalhos=self._chave_de_idempotencia(idempotency_key, obrigatoria=True),
        )
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    def emitir_cte_simplificado(
        self, pedido: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]:
        """`POST /v1/transportes/cte-simplificado/emitir` — transmite o CT-e Simplificado (`CTeSimplificadoTransmissaoIn`).

        `idempotency_key` é obrigatória (rota nova). Depois de emitido é um CT-e (modelo 57): consulta, eventos e
        DACTE são os métodos do CT-e.
        """
        return self._json(
            self._pedir(
                "POST",
                "/v1/transportes/cte-simplificado/emitir",
                corpo=pedido,
                cabecalhos=self._chave_de_idempotencia(idempotency_key, obrigatoria=True),
            )
        )

    def gerar_cteos(self, pedido: dict[str, Any], idempotency_key: str | None = None) -> bytes:
        """`POST /v1/transportes/cte-os` — XML do CT-e OS (modelo 67) assinado, **sem** transmissão.

        `idempotency_key` é opcional.
        """
        resposta = self._pedir(
            "POST",
            "/v1/transportes/cte-os",
            corpo=pedido,
            cabecalhos=self._chave_de_idempotencia(idempotency_key, obrigatoria=False),
        )
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    def emitir_cteos(
        self, pedido: dict[str, Any], idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/transportes/cte-os/emitir` — transmite o CT-e OS (`CTeOSTransmissaoIn`). `idempotency_key` é opcional."""
        return self._json(
            self._pedir(
                "POST",
                "/v1/transportes/cte-os/emitir",
                corpo=pedido,
                cabecalhos=self._chave_de_idempotencia(idempotency_key, obrigatoria=False),
            )
        )

    def obter_cteos(self, chave: str) -> dict[str, Any]:
        """`GET /v1/transportes/cte-os/{chave}` — situação do CT-e OS gravado, com os eventos."""
        return self._json(self._pedir("GET", f"/v1/transportes/cte-os/{chave}"))

    def xml_cteos(self, chave: str) -> bytes:
        """`GET /v1/transportes/cte-os/{chave}/xml` — `cteOSProc` guardado (ou o assinado, sem autorização)."""
        resposta = self._pedir("GET", f"/v1/transportes/cte-os/{chave}/xml")
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    def cancelar_cteos(
        self, chave: str, justificativa: str, ambiente: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/transportes/cte-os/{chave}/cancelar` — evento 110111 do CT-e OS.

        `ambiente`, se vier, só confirma o do CT-e OS gravado (divergente é 422).
        """
        corpo: dict[str, Any] = {"justificativa": justificativa}
        if ambiente is not None:
            corpo["ambiente"] = ambiente
        return self._json(
            self._pedir("POST", f"/v1/transportes/cte-os/{chave}/cancelar", corpo=corpo)
        )

    def carta_correcao_cteos(
        self, chave: str, correcoes: list[dict[str, Any]], ambiente: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/transportes/cte-os/{chave}/carta-correcao` — evento 110110 do CT-e OS.

        Cada correção é `{"grupo", "campo", "valor", "item"?}` (`CorrecaoIn`).
        """
        corpo: dict[str, Any] = {"correcoes": correcoes}
        if ambiente is not None:
            corpo["ambiente"] = ambiente
        return self._json(
            self._pedir("POST", f"/v1/transportes/cte-os/{chave}/carta-correcao", corpo=corpo)
        )

    def cancelar_cte(
        self, chave: str, justificativa: str, ambiente: str = "homologacao"
    ) -> dict[str, Any]:
        """`POST /v1/transportes/cte/{chave}/cancelar` — evento de cancelamento do CT-e."""
        return self._json(
            self._pedir(
                "POST",
                f"/v1/transportes/cte/{chave}/cancelar",
                corpo={"justificativa": justificativa, "ambiente": ambiente},
            )
        )

    def carta_correcao_cte(
        self, chave: str, correcoes: list[dict[str, Any]], ambiente: str = "homologacao"
    ) -> dict[str, Any]:
        """`POST /v1/transportes/cte/{chave}/carta-correcao` — evento 110110 do CT-e.

        Cada correção é `{"grupo", "campo", "valor", "item"?}` (`CorrecaoIn`), como no CT-e OS.
        """
        return self._json(
            self._pedir(
                "POST",
                f"/v1/transportes/cte/{chave}/carta-correcao",
                corpo={"correcoes": correcoes, "ambiente": ambiente},
            )
        )

    def registro_multimodal_cte(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/cte/{chave}/registro-multimodal` — evento 110160 (`RegistroMultimodalIn`).

        `corpo`: `{"registro", "documento"?, "ambiente"?}`. Só CT-e multimodal autorizado (rejeição 679).
        """
        return self._json(
            self._pedir("POST", f"/v1/transportes/cte/{chave}/registro-multimodal", corpo=corpo)
        )

    def comprovante_entrega_cte(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/cte/{chave}/comprovante-entrega` — evento 110180 (`ComprovanteEntregaIn`).

        `corpo`: data_hora, documento_recebedor, nome_recebedor, imagem_base64 (só serve ao hash, não é
        guardada), data_hora_hash, chaves_nfe?, posicao?, ambiente?.
        """
        return self._json(
            self._pedir("POST", f"/v1/transportes/cte/{chave}/comprovante-entrega", corpo=corpo)
        )

    def cancelar_comprovante_entrega_cte(
        self, chave: str, protocolo_comprovante: str, ambiente: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar` — evento 110181."""
        corpo: dict[str, Any] = {"protocolo_comprovante": protocolo_comprovante}
        if ambiente is not None:
            corpo["ambiente"] = ambiente
        return self._json(
            self._pedir(
                "POST", f"/v1/transportes/cte/{chave}/comprovante-entrega/cancelar", corpo=corpo
            )
        )

    def insucesso_entrega_cte(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/cte/{chave}/insucesso-entrega` — evento 110190 (`InsucessoEntregaIn`).

        `corpo`: data_hora_tentativa, motivo (1 a 4; o 4 exige justificativa), justificativa?, tentativa?,
        imagem_base64? com data_hora_hash?, chaves_nfe?, posicao?, ambiente?.
        """
        return self._json(
            self._pedir("POST", f"/v1/transportes/cte/{chave}/insucesso-entrega", corpo=corpo)
        )

    def cancelar_insucesso_entrega_cte(
        self, chave: str, protocolo_insucesso: str, ambiente: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar` — evento 110191."""
        corpo: dict[str, Any] = {"protocolo_insucesso": protocolo_insucesso}
        if ambiente is not None:
            corpo["ambiente"] = ambiente
        return self._json(
            self._pedir(
                "POST", f"/v1/transportes/cte/{chave}/insucesso-entrega/cancelar", corpo=corpo
            )
        )

    def gtv_cteos(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/cte-os/{chave}/gtv` — evento 110170 (`GTVIn`: `{"guias": [...], "ambiente"?}`)."""
        return self._json(self._pedir("POST", f"/v1/transportes/cte-os/{chave}/gtv", corpo=corpo))

    def desacordo_cte(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/cte/{chave}/desacordo` — evento 610110 do tomador sobre CT-e **recebido**.

        `corpo`: `{"observacao" (15 a 255 caracteres), "ambiente"?}`. O CT-e vem da distribuição DF-e do tenant;
        sem ele, `DOCUMENTO_RECEBIDO_NAO_ENCONTRADO`. O certificado é o do CNPJ base do tomador."""
        return self._json(
            self._pedir("POST", f"/v1/transportes/cte/{chave}/desacordo", corpo=corpo)
        )

    def cancelar_desacordo_cte(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/cte/{chave}/desacordo/cancelar` — evento 610111 (`{"protocolo_desacordo", "ambiente"?}`)."""
        return self._json(
            self._pedir("POST", f"/v1/transportes/cte/{chave}/desacordo/cancelar", corpo=corpo)
        )

    def desacordo_cteos(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/cte-os/{chave}/desacordo` — evento 610110 do tomador sobre CT-e OS recebido."""
        return self._json(
            self._pedir("POST", f"/v1/transportes/cte-os/{chave}/desacordo", corpo=corpo)
        )

    def cancelar_desacordo_cteos(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/cte-os/{chave}/desacordo/cancelar` — evento 610111 sobre CT-e OS recebido."""
        return self._json(
            self._pedir("POST", f"/v1/transportes/cte-os/{chave}/desacordo/cancelar", corpo=corpo)
        )

    def pagamento_operacao_mdfe(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/mdfe/{chave}/pagamento-operacao` — evento 110116 (`PagamentoOperacaoMDFeIn`).

        `corpo`: `{"quantidade_viagens", "numero_viagem", "pagamentos": [...]}`; só MDF-e rodoviário de TAC agregado."""
        return self._json(
            self._pedir("POST", f"/v1/transportes/mdfe/{chave}/pagamento-operacao", corpo=corpo)
        )

    def alteracao_pagamento_mdfe(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/mdfe/{chave}/alteracao-pagamento` — evento 110118 (`AlteracaoPagamentoMDFeIn`).

        `corpo`: `{"pagamento": {...}}` (um só `infPag` por evento); só MDF-e rodoviário, autor é o emitente."""
        return self._json(
            self._pedir("POST", f"/v1/transportes/mdfe/{chave}/alteracao-pagamento", corpo=corpo)
        )

    def confirmacao_servico_mdfe(self, chave: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/mdfe/{chave}/confirmacao-servico` — evento 110117 do contratante sobre MDF-e **recebido**

        (`corpo`: `{"ambiente"?}`)."""
        return self._json(
            self._pedir("POST", f"/v1/transportes/mdfe/{chave}/confirmacao-servico", corpo=corpo)
        )

    def cancelar_mdfe(self, chave: str, justificativa: str) -> dict[str, Any]:
        """`POST /v1/transportes/mdfe/{chave}/cancelar` — evento 110111 (cancelamento do MDF-e)."""
        return self._json(
            self._pedir(
                "POST",
                f"/v1/transportes/mdfe/{chave}/cancelar",
                corpo={"justificativa": justificativa},
            )
        )

    def encerrar_mdfe(
        self, chave: str, municipio_ibge: str, data_encerramento: str | None = None
    ) -> dict[str, Any]:
        """`POST /v1/transportes/mdfe/{chave}/encerrar` — evento 110112 (encerramento do MDF-e).

        `data_encerramento` é `AAAA-MM-DD`; omitida, a API usa o dia corrente em Brasília.
        """
        corpo: dict[str, Any] = {"municipio_ibge": municipio_ibge}
        if data_encerramento is not None:
            corpo["data_encerramento"] = data_encerramento
        return self._json(
            self._pedir("POST", f"/v1/transportes/mdfe/{chave}/encerrar", corpo=corpo)
        )

    def incluir_condutor_mdfe(self, chave: str, nome: str, cpf: str) -> dict[str, Any]:
        """`POST /v1/transportes/mdfe/{chave}/condutores` — evento 110114 (inclusão de condutor)."""
        return self._json(
            self._pedir(
                "POST",
                f"/v1/transportes/mdfe/{chave}/condutores",
                corpo={"nome": nome, "cpf": cpf},
            )
        )

    def incluir_dfe_mdfe(self, chave: str, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/transportes/mdfe/{chave}/dfe` — evento 110115 (`InclusaoDFeMDFeIn`)."""
        return self._json(self._pedir("POST", f"/v1/transportes/mdfe/{chave}/dfe", corpo=pedido))

    def consultar_distribuicao_mdfe(
        self,
        uf: str,
        *,
        ambiente: str = "2",
        cnpj: str | None = None,
        nsu: str | None = None,
    ) -> dict[str, Any]:
        """`POST /v1/transportes/mdfe/distribuicao/consultar` — um lote da distribuição DF-e do MDF-e.

        Sem `nsu`, continua do último NSU gravado (`distNSU`); com `nsu`, fecha uma lacuna (`consNSU`).
        Espera mandada pelo autorizador volta como `DISTRIBUICAO_EM_ESPERA` (429).
        """
        corpo: dict[str, Any] = {"uf": uf, "ambiente": ambiente}
        if cnpj:
            corpo["cnpj"] = cnpj
        if nsu:
            corpo["nsu"] = nsu
        return self._json(
            self._pedir("POST", "/v1/transportes/mdfe/distribuicao/consultar", corpo=corpo)
        )

    def recebidos_distribuicao_mdfe(
        self, *, ambiente: str | None = None, cnpj: str | None = None, limite: int = 20
    ) -> dict[str, Any]:
        """`GET /v1/transportes/mdfe/distribuicao/recebidos` — MDF-e e eventos recebidos."""
        caminho = f"/v1/transportes/mdfe/distribuicao/recebidos?limite={limite}"
        if ambiente:
            caminho += f"&ambiente={ambiente}"
        if cnpj:
            caminho += f"&cnpj={cnpj}"
        return self._json(self._pedir("GET", caminho))

    def controle_distribuicao_mdfe(self, *, ambiente: str | None = None) -> dict[str, Any]:
        """`GET /v1/transportes/mdfe/distribuicao/controle` — último NSU, lacunas e espera."""
        caminho = "/v1/transportes/mdfe/distribuicao/controle"
        if ambiente:
            caminho += f"?ambiente={ambiente}"
        return self._json(self._pedir("GET", caminho))

    # --- Contrato v2: o mesmo envelope para todo modelo com motor (`GET /v2/capacidades`) ----------

    def emitir_v2(self, modelo: str, referencia: str, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v2/{modelo}/documentos` — emite um documento de qualquer modelo com motor no v2.

        `modelo` é o do contrato (`nfe`, `nfce`, `nfse-nacional`, `nfse-municipal`, `cte`, `cteos`, `cte-simplificado`,
        `mdfe`, `nfcom`, `nfag`, `nfgas`, `nf3e`, `dce`, `bpe`, `bpe-tm`, `bpe-ta`). A
        `referencia` (32 letras ou dígitos) vai no pedido e é a chave de idempotência: repetir o mesmo corpo devolve o
        mesmo documento, sem novo envio. A rejeição da autoridade não é erro: vem em `estado` e `rejeicao`.

        Tributos aproximados (Lei 12.741/2012), calculados por quem emite: na NF-e e na NFC-e, `vTotTrib_cents` por item e
        no total, e, opcional, `vTotTribPorEsfera` (federal, estadual e municipal, que somam o total e vão no `infCpl`);
        na NFS-e nacional, `documento.valores.trib.totTrib`. Sem ele, a NFS-e de ME/EPP e de não optante sai com 0,00 e a
        resposta traz o aviso `TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`.

        O pedido usa as tags do leiaute com a unidade no nome: centavos e partes por milhão inteiros, quantidade em
        texto. O OpenAPI (`components.schemas.*.example`) traz um exemplo completo de cada transporte. Os campos da v1 em
        texto decimal, que os transportes usavam, continuam aceitos, mas estão obsoletos.
        """
        if not referencia:
            raise ValueError("referencia é obrigatória: é o que impede emissão duplicada")
        resposta = self._pedir(
            "POST",
            f"/v2/{modelo}/documentos",
            corpo={**pedido, "referencia": referencia},
            cabecalhos={"Idempotency-Key": referencia},
        )
        return self._json(resposta)

    def documento_v2(self, modelo: str, referencia: str) -> dict[str, Any]:
        """`GET /v2/{modelo}/documentos/{referencia}` — estado com a prova, sem ir à autoridade."""
        return self._json(self._pedir("GET", f"/v2/{modelo}/documentos/{referencia}"))

    def reconsultar_v2(self, modelo: str, referencia: str) -> dict[str, Any]:
        """`POST /v2/{modelo}/documentos/{referencia}/reconsultar` — pergunta à autoridade; nunca reenvia."""
        return self._json(self._pedir("POST", f"/v2/{modelo}/documentos/{referencia}/reconsultar"))

    def xml_v2(self, modelo: str, referencia: str) -> bytes:
        """`GET /v2/{modelo}/documentos/{referencia}/xml` — o XML com a prova; sem ela é 409."""
        resposta = self._pedir("GET", f"/v2/{modelo}/documentos/{referencia}/xml")
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    def pdf_v2(
        self, modelo: str, referencia: str, *, largura: Literal["80", "58"] | None = None
    ) -> bytes:
        """`GET /v2/{modelo}/documentos/{referencia}/pdf` — DANFE, DANFCe, DANFSe, DACTE, DACTE OS ou DAMDFE.

        `largura` é a bobina do cupom da NFC-e em mm (padrão 80); os outros impressos a recusam.
        """
        consulta = f"?largura={largura}" if largura else ""
        resposta = self._pedir("GET", f"/v2/{modelo}/documentos/{referencia}/pdf{consulta}")
        if not resposta.corpo.startswith(b"%PDF"):
            raise ErroDeRede("a API respondeu sem PDF")
        return resposta.corpo

    def previa_v2(
        self,
        modelo: str,
        pedido: dict[str, Any],
        *,
        formato: Literal["a4", "simplificado", "cupom"] | None = None,
        largura: Literal["80", "58"] | None = None,
    ) -> bytes:
        """`POST /v2/{modelo}/previa` — papel de treino: o PDF do pedido, com a faixa SEM VALOR FISCAL.

        O `pedido` é o mesmo da emissão. Nada é transmitido, numerado nem gravado, e não precisa de certificado.
        `modelo`: `nfe`, `nfce`, `nfse-nacional`, `cte`, `cteos`, `cte-simplificado` ou `mdfe`; `formato` é da NF-e e
        da NFC-e, `largura` do cupom da NFC-e.
        """
        resposta = self._pedir(
            "POST",
            f"/v2/{modelo}/previa",
            consulta={"formato": formato, "largura": largura},
            corpo=pedido,
        )
        if not resposta.corpo.startswith(b"%PDF"):
            raise ErroDeRede("a API respondeu sem PDF")
        return resposta.corpo

    def pedir_evento_v2(
        self,
        modelo: str,
        referencia: str,
        tipo: str,
        idempotencia: str,
        dados: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """`POST /v2/{modelo}/documentos/{referencia}/eventos` — cancelamento, carta de correção, encerramento...

        Os tipos de cada modelo estão em `GET /v2/capacidades`. Repetir a mesma `idempotencia` não reenvia; a exceção
        são os eventos de `dados` tipado da NF-e e da NFC-e (conciliação financeira, entrega, ator interessado e os cancelamentos)
        em `situacao_incerta`: repetir devolve a resposta já gravada ou, sem ela, reenvia o mesmo evento na mesma sequência.
        Com o mesmo pedido ainda em andamento, a resposta é 409 `IDEMPOTENCIA_EM_ANDAMENTO`.
        """
        corpo = {"tipo": tipo, "idempotencia": idempotencia, "dados": dados or {}}
        return self._json(
            self._pedir("POST", f"/v2/{modelo}/documentos/{referencia}/eventos", corpo=corpo)
        )

    def eventos_v2(self, modelo: str, referencia: str) -> list[dict[str, Any]]:
        """`GET /v2/{modelo}/documentos/{referencia}/eventos` — linha do tempo, com prova e recusas."""
        dados = self._decodificar(
            self._pedir("GET", f"/v2/{modelo}/documentos/{referencia}/eventos")
        )
        return list(dados)

    def reconsultar_evento_v2(
        self, modelo: str, referencia: str, idempotencia: str
    ) -> dict[str, Any]:
        """`POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — decide o evento incerto."""
        return self._json(
            self._pedir(
                "POST",
                f"/v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
            )
        )

    def xml_evento_v2(self, modelo: str, referencia: str, tipo: str, sequencia: int = 1) -> bytes:
        """`GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — o evento com o protocolo."""
        resposta = self._pedir(
            "GET", f"/v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml"
        )
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    def nao_encerrados_mdfe(
        self, uf: str, ambiente: str = "2", cnpj: str | None = None
    ) -> dict[str, Any]:
        """`GET /v1/transportes/mdfe/nao-encerrados` — MDF-e do emitente ainda não encerrados.

        Consulta o autorizador (`MDFeConsNaoEnc`); `cnpj` omitido vale o do certificado ativo.
        """
        caminho = f"/v1/transportes/mdfe/nao-encerrados?uf={uf}&ambiente={ambiente}"
        if cnpj:
            caminho += f"&cnpj={cnpj}"
        return self._json(self._pedir("GET", caminho))

    def status_transporte(self, documento: str, uf: str, ambiente: str = "2") -> dict[str, Any]:
        """`GET /v1/transportes/status` — situação do serviço de CT-e/MDF-e por UF."""
        return self._json(
            self._pedir(
                "GET",
                f"/v1/transportes/status?documento={documento}&uf={uf}&ambiente={ambiente}",
            )
        )

    # --- Integra Contador (ADR 0042) --------------------------------------------------------------

    def gravar_credencial_integra(
        self, *, contratante_cnpj: str, consumer_key: str, consumer_secret: str
    ) -> dict[str, Any]:
        """`PUT /v1/me/integra-contador/credencial` — só do dono do tenant; o segredo nunca volta."""
        corpo = {
            "contratante_cnpj": contratante_cnpj,
            "consumer_key": consumer_key,
            "consumer_secret": consumer_secret,
        }
        return self._json(self._pedir("PUT", "/v1/me/integra-contador/credencial", corpo=corpo))

    def credencial_integra(self) -> dict[str, Any]:
        """`GET /v1/me/integra-contador/credencial` — `configurada` e o CNPJ do contratante."""
        return self._json(self._pedir("GET", "/v1/me/integra-contador/credencial"))

    def apagar_credencial_integra(self) -> None:
        """`DELETE /v1/me/integra-contador/credencial` — idempotente."""
        self._pedir("DELETE", "/v1/me/integra-contador/credencial")

    def _consulta_integra(self, caminho: str, **query: str | None) -> dict[str, Any]:
        texto = urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        return self._json(self._pedir("GET", f"/v1/integra-contador/pgdasd/{caminho}?{texto}"))

    def declaracoes_pgdasd(
        self,
        contribuinte: str,
        *,
        ambiente: str,
        ano_calendario: str | None = None,
        periodo_apuracao: str | None = None,
    ) -> dict[str, Any]:
        """`GET /v1/integra-contador/pgdasd/declaracoes` — índice por ano-calendário **ou** período."""
        return self._consulta_integra(
            "declaracoes",
            ambiente=ambiente,
            contribuinte=contribuinte,
            ano_calendario=ano_calendario,
            periodo_apuracao=periodo_apuracao,
        )

    def ultima_declaracao_pgdasd(
        self, contribuinte: str, periodo_apuracao: str, *, ambiente: str
    ) -> dict[str, Any]:
        """`GET /v1/integra-contador/pgdasd/declaracoes/ultima` — declaração e recibo em PDF base64."""
        return self._consulta_integra(
            "declaracoes/ultima",
            ambiente=ambiente,
            contribuinte=contribuinte,
            periodo_apuracao=periodo_apuracao,
        )

    def declaracao_pgdasd(
        self, contribuinte: str, numero_declaracao: str, *, ambiente: str
    ) -> dict[str, Any]:
        """`GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}`"""
        return self._consulta_integra(
            f"declaracoes/{numero_declaracao}", ambiente=ambiente, contribuinte=contribuinte
        )

    def extrato_das_pgdasd(
        self, contribuinte: str, numero_das: str, *, ambiente: str
    ) -> dict[str, Any]:
        """`GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato`"""
        return self._consulta_integra(
            f"das/{numero_das}/extrato", ambiente=ambiente, contribuinte=contribuinte
        )

    def calcular_declaracao_pgdasd(self, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/integra-contador/pgdasd/declaracoes/calculo` — valores da Receita sem transmitir."""
        return self._json(
            self._pedir("POST", "/v1/integra-contador/pgdasd/declaracoes/calculo", corpo=pedido)
        )

    def _escrita_integra(
        self, caminho: str, pedido: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError(
                "idempotency_key é obrigatória: é o que impede ato duplicado na Receita"
            )
        resposta = self._pedir(
            "POST", caminho, corpo=pedido, cabecalhos={"Idempotency-Key": idempotency_key}
        )
        return self._json(resposta)

    def declarar_pgdasd(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/integra-contador/pgdasd/declaracoes` — ato oficial perante a Receita.

        Repetir a mesma chave nunca transmite de novo. 504 `INTEGRA_CONTADOR_RESULTADO_INDETERMINADO` pede
        `reconciliar_operacao_integra`, nunca outro envio.
        """
        return self._escrita_integra(
            "/v1/integra-contador/pgdasd/declaracoes", pedido, idempotency_key
        )

    def gerar_das_pgdasd(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/integra-contador/pgdasd/das` — DAS mensal, de cobrança, de processo ou avulso."""
        return self._escrita_integra("/v1/integra-contador/pgdasd/das", pedido, idempotency_key)

    def operacao_integra(self, operacao_id: str) -> dict[str, Any]:
        """`GET /v1/integra-contador/operacoes/{operacao_id}` — situação e prova."""
        return self._json(self._pedir("GET", f"/v1/integra-contador/operacoes/{operacao_id}"))

    def gravar_limites_integra(
        self,
        *,
        janela: str,
        teto_requisicoes: int,
        orcamento_centavos: int,
        aviso_percentual: int = 80,
    ) -> dict[str, Any]:
        """`PUT /v1/me/integra-contador/limites` — teto e orçamento por janela (D37); sem eles, produção não chama."""
        corpo = {
            "janela": janela,
            "teto_requisicoes": teto_requisicoes,
            "orcamento_centavos": orcamento_centavos,
            "aviso_percentual": aviso_percentual,
        }
        return self._json(self._pedir("PUT", "/v1/me/integra-contador/limites", corpo=corpo))

    def limites_integra(self) -> dict[str, Any]:
        """`GET /v1/me/integra-contador/limites`"""
        return self._json(self._pedir("GET", "/v1/me/integra-contador/limites"))

    def consumo_integra(self) -> dict[str, Any]:
        """`GET /v1/integra-contador/consumo` — uso da janela contra o teto e o orçamento."""
        return self._json(self._pedir("GET", "/v1/integra-contador/consumo"))

    def enviar_termo_procurador_integra(
        self, *, ambiente: str, procurador: str, contribuinte: str, xml_base64: str
    ) -> dict[str, Any]:
        """`POST /v1/integra-contador/procuradores/termo` — o termo assinado vai como veio; o token fica selado."""
        corpo = {
            "ambiente": ambiente,
            "procurador": procurador,
            "contribuinte": contribuinte,
            "xml_base64": xml_base64,
        }
        return self._json(
            self._pedir("POST", "/v1/integra-contador/procuradores/termo", corpo=corpo)
        )

    def consultar_integra(self, pedido: dict[str, Any]) -> dict[str, Any]:
        """`POST /v1/integra-contador/consultas` — `pedido.pedido.servico` é o idServico do catálogo."""
        return self._json(self._pedir("POST", "/v1/integra-contador/consultas", corpo=pedido))

    def transmitir_integra(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/integra-contador/transmissoes` — ato oficial (DEFIS, opção de regime) com confirmação."""
        return self._escrita_integra("/v1/integra-contador/transmissoes", pedido, idempotency_key)

    def emitir_integra(self, pedido: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """`POST /v1/integra-contador/emissoes` — DAS do MEI, CCMEI e DAS de excesso, com idempotência."""
        return self._escrita_integra("/v1/integra-contador/emissoes", pedido, idempotency_key)

    def reconciliar_operacao_integra(
        self, operacao_id: str, *, liberar_reenvio: bool = False
    ) -> dict[str, Any]:
        """`POST /v1/integra-contador/operacoes/{operacao_id}/reconciliar` — consulta, nunca reenvia.

        Sem declaração ou DAS novo no índice a operação continua aberta (com `aviso`): ausência na consulta não
        prova que a Receita não recebeu. `liberar_reenvio=True` é a decisão explícita de quem opera, depois de
        conferir no portal, e só vale para operação `indeterminada`.
        """
        return self._json(
            self._pedir(
                "POST",
                f"/v1/integra-contador/operacoes/{operacao_id}/reconciliar",
                corpo={"liberar_reenvio": liberar_reenvio},
            )
        )

    # --- BP-e (modelo 63): normal, TM e TA --------------------------------------------------------

    #: Rota de cada variante: `bpe` (normal), `bpe-tm` (transporte metropolitano) e `bpe-ta` (transporte aéreo).
    VARIANTES_BPE: Final = ("bpe", "bpe-tm", "bpe-ta")

    @classmethod
    def _rota_bpe(
        cls, variante: str, so_em: tuple[str, ...] | None = None, *, o_que: str = ""
    ) -> str:
        """`/v1/<variante>`; recusa variante desconhecida e operação que a variante não tem (sem ir à rede)."""
        if variante not in cls.VARIANTES_BPE:
            raise ValueError(
                f"variante do BP-e desconhecida: {variante!r} (use {cls.VARIANTES_BPE})"
            )
        if so_em is not None and variante not in so_em:
            raise ValueError(f"{o_que} não existe no {variante}; existe em {so_em}")
        return f"/v1/{variante}"

    def gerar_bpe(self, variante: str, pedido: dict[str, Any]) -> bytes:
        """`POST /v1/<variante>` — XML assinado em homologação, **sem** transmissão."""
        return self._xml(self._pedir("POST", self._rota_bpe(variante), corpo=pedido))

    def emitir_bpe(
        self, variante: str, pedido: dict[str, Any], idempotency_key: str
    ) -> dict[str, Any]:
        """`POST /v1/<variante>/emitir` — numera, assina e transmite (ou, com `contingencia`, gera off-line).

        A `Idempotency-Key` (8 a 120 caracteres) é obrigatória e é o **único** retry seguro: a mesma chave com o
        mesmo corpo devolve o mesmo bilhete (`ja_existia: True`); com outro corpo é `IDEMPOTENCIA_CONFLITO`. Depois de
        `AUTORIZADOR_INACESSIVEL`, consulte o bilhete (`consultar_bpe`) antes de repetir.
        """
        if not idempotency_key:
            raise ValueError("idempotency_key é obrigatória: é o que impede emissão duplicada")
        resposta = self._pedir(
            "POST",
            f"{self._rota_bpe(variante)}/emitir",
            corpo=pedido,
            cabecalhos={"Idempotency-Key": idempotency_key},
        )
        return self._json(resposta)

    def status_bpe(self, uf: str, ambiente: str = "homologacao") -> dict[str, Any]:
        """`GET /v1/bpe/status` — status do serviço do autorizador do BP-e da UF (`cStat 107` não autoriza nada)."""
        return self._json(self._pedir("GET", f"/v1/bpe/status?uf={uf}&ambiente={ambiente}"))

    def obter_bpe(self, variante: str, chave: str) -> dict[str, Any]:
        """`GET /v1/<variante>/{chave}` — situação gravada, sem ir ao autorizador."""
        return self._json(self._pedir("GET", f"{self._rota_bpe(variante)}/{chave}"))

    def consultar_bpe(self, variante: str, chave: str) -> dict[str, Any]:
        """`POST /v1/<variante>/{chave}/consultar` — pergunta ao autorizador e completa a prova; nunca reenvia."""
        return self._json(self._pedir("POST", f"{self._rota_bpe(variante)}/{chave}/consultar"))

    def evento_bpe(
        self, variante: str, chave: str, tipo: str, dados: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """`POST /v1/<variante>/{chave}/eventos` — cancelamento, não embarque, alteração de poltrona etc.

        Os tipos aceitos dependem da variante (a API recusa com 422 o que ela não tem).
        """
        return self._json(
            self._pedir(
                "POST",
                f"{self._rota_bpe(variante)}/{chave}/eventos",
                corpo={"tipo": tipo, "dados": dados or {}},
            )
        )

    def eventos_bpe(self, variante: str, chave: str) -> list[dict[str, Any]]:
        """`GET /v1/<variante>/{chave}/eventos` — eventos gravados, com a prova."""
        resposta = self._pedir("GET", f"{self._rota_bpe(variante)}/{chave}/eventos")
        dados = self._decodificar(resposta)
        if not isinstance(dados, list):
            raise ErroDeRede("resposta JSON não é uma lista")
        return dados

    def xml_bpe(self, variante: str, chave: str) -> bytes:
        """`GET /v1/<variante>/{chave}/xml` — `bpeProc` (ou `bpeTMProc`) guardado; só no BP-e normal e no TM.

        O BP-e TA não tem XSD de processado: use `protocolo_bpe` e `xml_assinado_bpe`.
        """
        rota = self._rota_bpe(variante, ("bpe", "bpe-tm"), o_que="o XML processado")
        return self._xml(self._pedir("GET", f"{rota}/{chave}/xml"))

    def protocolo_bpe(self, chave: str) -> bytes:
        """`GET /v1/bpe-ta/{chave}/protocolo` — `protBPe`, a prova de autorização do BP-e TA."""
        return self._xml(self._pedir("GET", f"/v1/bpe-ta/{chave}/protocolo"))

    def xml_assinado_bpe(self, chave: str) -> bytes:
        """`GET /v1/bpe-ta/{chave}/xml-assinado` — `BPeTA` assinado, como foi transmitido."""
        return self._xml(self._pedir("GET", f"/v1/bpe-ta/{chave}/xml-assinado"))

    def dabpe(self, variante: str, chave: str) -> bytes:
        """`GET /v1/<variante>/{chave}/dabpe` — DABPE em PDF; o BP-e TM não tem documento auxiliar."""
        rota = self._rota_bpe(variante, ("bpe", "bpe-ta"), o_que="o DABPE")
        resposta = self._pedir("GET", f"{rota}/{chave}/dabpe")
        if not resposta.corpo.startswith(b"%PDF"):
            raise ErroDeRede("a API respondeu sem PDF")
        return resposta.corpo

    @staticmethod
    def _xml(resposta: Resposta) -> bytes:
        if not resposta.corpo.lstrip().startswith(b"<"):
            raise ErroDeRede("a API respondeu sem XML")
        return resposta.corpo

    # --- exportação de XML em lote (ADR 0025) ---------------------------------------------------

    def solicitar_exportacao(self, *, inicio: str, fim: str, **filtros: Any) -> dict[str, Any]:
        """`POST /v1/exportacoes` — pede o ZIP do período (data de emissão, com fuso).

        `filtros`: `documentos`, `direcoes`, `situacoes`, `incluir_eventos`. Pedido igual já vigente devolve o mesmo
        pedido. Com a credencial do acesso delegado (contador), só o que a delegação cobre.
        """
        return self._json(
            self._pedir("POST", "/v1/exportacoes", corpo={"inicio": inicio, "fim": fim, **filtros})
        )

    def exportacoes(self, *, limite: int = 50) -> list[dict[str, Any]]:
        """`GET /v1/exportacoes` — pedidos que esta credencial alcança, do mais novo para o mais antigo."""
        dados = self._decodificar(self._pedir("GET", f"/v1/exportacoes?limite={limite}"))
        if not isinstance(dados, list):
            raise ErroDeRede("a API respondeu sem lista de exportações")
        return [dict(item) for item in dados]

    def exportacao(self, exportacao_id: str) -> dict[str, Any]:
        """`GET /v1/exportacoes/{id}` — estado, progresso, contagem e arquivo."""
        return self._json(self._pedir("GET", f"/v1/exportacoes/{exportacao_id}"))

    def cancelar_exportacao(self, exportacao_id: str) -> dict[str, Any]:
        """`DELETE /v1/exportacoes/{id}` — cancela e apaga a cópia gerada (o XML fiscal fica)."""
        return self._json(self._pedir("DELETE", f"/v1/exportacoes/{exportacao_id}"))

    def baixar_exportacao(self, exportacao_id: str) -> bytes:
        """`GET /v1/exportacoes/{id}/arquivo` — o ZIP, conferido contra o SHA-256 que a API declarou."""
        resposta = self._pedir(
            "GET",
            f"/v1/exportacoes/{exportacao_id}/arquivo",
            cabecalhos={"Accept": "application/zip"},
        )
        if not resposta.corpo.startswith(b"PK"):
            raise ErroDeRede("a API respondeu sem ZIP")
        declarado = {k.lower(): v for k, v in resposta.cabecalhos.items()}.get("x-arquivo-sha256")
        if declarado and hashlib.sha256(resposta.corpo).hexdigest() != declarado:
            raise ErroDeRede(
                "o ZIP recebido não confere com o SHA-256 declarado (download incompleto?)"
            )
        return resposta.corpo

    # --- importação em lote da NFS-e com prévia (contrato v2) -------------------------------------

    def enviar_importacao(
        self, modelo: str, nome_arquivo: str, conteudo: bytes, **campos: str
    ) -> dict[str, Any]:
        """`POST /v2/{modelo}/importacoes` — a prévia do CSV ou TXT, linha a linha; nada é emitido.

        `modelo`: `nfse-nacional` ou `nfse-municipal`. `campos`: `ambiente`, `emitente_cnpj`, `emitente_municipio`,
        `emitente_simples`, `emitente_regime_especial` e os opcionais do formulário.
        """
        formulario: dict[str, CampoFormulario] = {
            **campos,
            "arquivo": (nome_arquivo, conteudo, "text/csv"),
        }
        return self._json(self._pedir("POST", f"/v2/{modelo}/importacoes", formulario=formulario))

    def confirmar_importacao(
        self, modelo: str, importacao_id: str, hash_previa: str
    ) -> dict[str, Any]:
        """`POST .../{id}/confirmar` — vale uma vez; as linhas válidas da prévia vão para a emissão."""
        caminho = f"/v2/{modelo}/importacoes/{importacao_id}/confirmar"
        return self._json(self._pedir("POST", caminho, corpo={"hash_previa": hash_previa}))

    def cancelar_importacao(self, modelo: str, importacao_id: str) -> dict[str, Any]:
        """`POST .../{id}/cancelar` — desiste das linhas ainda não enviadas, ou descarta a prévia. Pode ser repetido."""
        caminho = f"/v2/{modelo}/importacoes/{importacao_id}/cancelar"
        return self._json(self._pedir("POST", caminho))

    def importacao(self, modelo: str, importacao_id: str) -> dict[str, Any]:
        """`GET /v2/{modelo}/importacoes/{id}` — linhas por situação e documentos por estado."""
        return self._json(self._pedir("GET", f"/v2/{modelo}/importacoes/{importacao_id}"))

    def linhas_da_importacao(
        self, modelo: str, importacao_id: str, **filtros: Any
    ) -> dict[str, Any]:
        """`GET .../{id}/linhas` — resultado por linha; `filtros`: `situacao`, `limite`, `deslocamento`."""
        caminho = f"/v2/{modelo}/importacoes/{importacao_id}/linhas"
        return self._json(self._pedir("GET", caminho, consulta=filtros))

    def baixar_recusadas(self, modelo: str, importacao_id: str) -> bytes:
        """`GET .../{id}/recusadas` — CSV das linhas sem nota, com o motivo, para corrigir e reenviar."""
        return self._pedir(
            "GET",
            f"/v2/{modelo}/importacoes/{importacao_id}/recusadas",
            cabecalhos={"Accept": "text/csv"},
        ).corpo


__all__ = [
    "CODIGO_TIMEOUT",
    "Cliente",
    "ErroApi",
    "ErroDeRede",
    "Resposta",
    "Transporte",
    "transporte_urllib",
]
