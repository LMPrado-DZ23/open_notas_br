"""Integra Contador simulado em processo: autenticação, gerenciador e PGDAS-D, como `httpx.MockTransport`.

Serve aos testes e ao `ambiente=simulacao` das rotas. Não abre rede e marca toda prova como sintética (o PDF
devolvido é um marcador, não documento da Receita). O que é fiel à especificação baixada
(`sources/oficiais/integra-contador-2026-12-13/`, arquivo de páginas `F-IC-DOC-PAGINAS-20261213`):

- autenticação do guia rápido (`Basic`, `Role-Type: TERCEIROS`, `grant_type=client_credentials`, `access_token`,
  `jwt_token`, `expires_in`); 401 com token vencido;
- recusas do gerenciador (`doc-mensagens-do-gerenciador.html`): contratante diferente (018), jwt inválido (041),
  tipo de serviço errado para o caminho (017), serviço fora do catálogo (052), tipo de contribuinte (043), autor
  diferente do contratante sem termo do procurador (019 e 020) e sem procuração no e-CAC (022);
- serviços do PGDAS-D com o leiaute das páginas de entrada e saída e as mensagens `MSG_ISN_*` da página de
  mensagens, com o estado (declarações e DAS) guardado por contribuinte e período;
- número da declaração como no exemplo oficial (8 dígitos do CNPJ, AAAAMM e sequencial de 3) e tipo da
  declaração conferido contra o que já foi transmitido (regra a e `MSG_ISN_041`).

O que **não** é da especificação e por isso é declarado:

- o cálculo da Receita não é público: `calcular` é injetável e, por omissão, devolve os valores enviados para
  comparação (ou nenhum). No simulador a comparação prova o fluxo, não o valor;
- a página não diz o HTTP das mensagens `EntradaIncorreta-PGDASD-*`: o simulador usa 400, a convenção das
  `EntradaIncorreta-ICGERENCIADOR-*`; o cliente trata 400 e 200 com essa mensagem como recusa;
- a saída com `indicadorTransmissao=false` não tem exemplo: o simulador devolve o mesmo objeto da entrega, só
  com `valoresDevidos`;
- mTLS não existe aqui (o `MockTransport` não tem TLS).

Falhas injetáveis (`falhar`): HTTP 429, 500, 503 e 504 ou queda de rede, **antes** do efeito (nada gravado) ou
**depois** (gravado e resposta perdida) — o caso que obriga a consultar antes de repetir.
"""

from __future__ import annotations

import base64
import itertools
import json
import secrets
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final

import httpx

from app.core.erro_seguro import cnpj_recebido
from app.integra_contador.catalogo import (
    ENVIAR_TERMO_PROCURADOR,
    SERVICOS,
    URL_AUTENTICACAO,
    Servico,
    TipoCaminho,
)
from app.integra_contador.cliente import CacheDeTokens
from app.integra_contador.simulador_base import PDF_SIMULADO, Recusa
from app.integra_contador.simulador_servicos import EstadoServicos, ServicosSimulados

VALIDADE_TOKEN_S: Final = 2008  # o valor do exemplo do guia rápido
#: Sistemas que aceitam contribuinte CPF: Procurações (outorgante PF, exemplo da página) e Autentica Procurador
#: ("O sistema aceita contribuintes do tipo 1 e 2"), CCMEI (a situação cadastral é por CPF, `CRT-5010`) e os
#: exemplos de PAGTOWEB, SICALC (DARF de PF) e SITFIS, que trazem contribuinte tipo 1, e o Caixa Postal e a DCTFWeb ("tipo
#: 1 e 2"). Os do Simples Nacional e o DTE ("apenas tipo 2") são por CNPJ.
ACEITAM_CPF: Final = frozenset(
    {
        "PROCURACOES",
        "AUTENTICAPROCURADOR",
        "CCMEI",
        "PAGTOWEB",
        "SICALC",
        "SITFIS",
        "CAIXAPOSTAL",
        "DCTFWEB",
    }
)
SUCESSO: Final = {"codigo": "Sucesso-PGDASD", "texto": "Requisição efetuada com sucesso."}
#: Domínio de atividades do PGDAS-D (`dados_de_dominio`): ids 1 a 43.
ATIVIDADES: Final = range(1, 44)

Calculadora = Callable[[dict[str, Any]], list[dict[str, Any]]]


@dataclass
class Falha:
    id_servico: str
    #: HTTP a devolver, ou `None` para queda de rede.
    status: int | None
    depois: bool


@dataclass
class _Declaracao:
    numero: str
    tipo: int
    data_hora: str
    valores: list[dict[str, Any]]


@dataclass
class _Das:
    numero: str
    cnpj: str
    periodo: str
    operacao: str
    data_hora: str
    total: Decimal
    composicao: list[dict[str, Any]] = field(default_factory=list)


def _ecoar_comparacao(dados: dict[str, Any]) -> list[dict[str, Any]]:
    return list(dados.get("valoresParaComparacao") or [])


def _pgdasd(numero: int, texto: str) -> Recusa:
    return Recusa(400, f"EntradaIncorreta-PGDASD-MSG_ISN_{numero:03d}", texto)


def _gerenciador(status: int, tipo: str, numero: int, texto: str) -> Recusa:
    return Recusa(status, f"{tipo}-ICGERENCIADOR-{numero:03d}", texto)


class SimuladorIntegraContador(ServicosSimulados):
    """Estado em memória de um contratante: tokens, procurações, declarações e DAS (e o dos demais serviços em
    `servicos`)."""

    def __init__(
        self,
        *,
        consumer_key: str,
        consumer_secret: str,
        contratante: str,
        procuracoes: set[tuple[str, str]] | None = None,
        procuracao_universal: bool = False,
        calcular: Calculadora = _ecoar_comparacao,
        processos: dict[int, Decimal] | None = None,
    ) -> None:
        self._basic = (
            "Basic " + base64.b64encode(f"{consumer_key}:{consumer_secret}".encode()).decode()
        )
        self.contratante = contratante
        self.procuracoes = set(procuracoes or ())
        self.procuracao_universal = procuracao_universal
        self.tokens_procurador: set[str] = set()
        self.calcular = calcular
        self.processos = dict(processos or {})
        self.declaracoes: dict[tuple[str, str], list[_Declaracao]] = {}
        self.das: dict[str, _Das] = {}
        self.falhas: deque[Falha] = deque()
        #: `(caminho, idServico)` de cada pedido que passou da autenticação: conta o que seria bilhetado.
        self.chamadas: list[tuple[str, str]] = []
        self.autenticacoes = 0
        self.servicos = EstadoServicos()
        #: Data do simulador (AAAAMMDD) para a validade da procuração no e-CAC; fixa, sem relógio.
        self.hoje = "20270101"
        #: Cabeçalhos de cada pedido que passou da autenticação (o teste confere o `X-Request-Tag`).
        self.cabecalhos: list[dict[str, str]] = []
        self._token: tuple[str, str] | None = None
        #: Cache de quem fala com este simulador: token simulado nunca entra no cache do processo, que vai à Receita.
        self.cache = CacheDeTokens()
        self._sequencia = itertools.count(1)

    # -- controle dos testes -----------------------------------------------------------------------------------

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._tratar)

    def expirar_tokens(self) -> None:
        self._token = None

    def falhar(self, id_servico: str, status: int | None, *, depois: bool = False) -> None:
        self.falhas.append(Falha(id_servico, status, depois))

    def _proximo(self) -> int:
        return next(self._sequencia)

    def _data_hora(self) -> str:
        """Carimbo sintético e crescente, sem relógio (o teste não depende da hora da máquina)."""
        return f"2027010100{self._proximo():04d}"

    # -- HTTP ------------------------------------------------------------------------------------------------

    def _tratar(self, pedido: httpx.Request) -> httpx.Response:
        if str(pedido.url) == URL_AUTENTICACAO:
            return self._autenticar(pedido)
        if self._token is None or pedido.headers.get("authorization") != f"Bearer {self._token[0]}":
            return httpx.Response(401, json={"title": "Unauthorized", "status": 401})
        corpo = json.loads(pedido.content)
        caminho = pedido.url.path.rsplit("/", 1)[-1]
        servico_id = str(corpo.get("pedidoDados", {}).get("idServico"))
        try:
            servico = self._conferir_gerenciador(pedido, corpo, caminho, self._token[1])
            self.chamadas.append((caminho, servico.id_servico))
            self.cabecalhos.append(dict(pedido.headers))
            falha = self._falha(servico_id)
            if falha is not None and not falha.depois:
                return self._falhar(falha)
            try:
                bruto = corpo["pedidoDados"]["dados"]
                dados = json.loads(bruto, parse_float=Decimal) if bruto else {}
            except (TypeError, ValueError):
                raise _pgdasd(46, "O json não está em um formato válido.") from None
            especial = self.resposta_especial(
                servico, corpo["contribuinte"]["numero"], corpo["autorPedidoDados"]["numero"], dados
            )
            if especial is None:
                status = 200
                mensagens, saida = self._servico(servico, corpo["contribuinte"]["numero"], dados)
            else:
                status, mensagens, saida, extras = especial
                if status in (204, 304):
                    return httpx.Response(status, headers=extras)
        except Recusa as recusa:
            return self._responder(
                corpo, recusa.status, [{"codigo": recusa.codigo, "texto": recusa.texto}]
            )
        if falha is not None:
            return self._falhar(falha)
        return self._responder(corpo, status, mensagens, saida)

    def _autenticar(self, pedido: httpx.Request) -> httpx.Response:
        if (
            pedido.headers.get("authorization") != self._basic
            or pedido.headers.get("role-type") != "TERCEIROS"
        ):
            return httpx.Response(401, json={"error": "invalid_client"})
        if pedido.content != b"grant_type=client_credentials":
            return httpx.Response(400, json={"error": "unsupported_grant_type"})
        self.autenticacoes += 1
        self._token = (secrets.token_hex(16), secrets.token_urlsafe(24))
        return httpx.Response(
            200,
            json={
                "expires_in": VALIDADE_TOKEN_S,
                "scope": "default",
                "token_type": "Bearer",
                "access_token": self._token[0],
                "jwt_token": self._token[1],
            },
        )

    def _conferir_gerenciador(
        self, pedido: httpx.Request, corpo: dict[str, Any], caminho: str, jwt: str
    ) -> Servico:
        if pedido.headers.get("jwt_token") != jwt:
            raise _gerenciador(403, "AcessoNegado", 41, "Acesso negado. HEADER jwt_token inválido.")
        if corpo["contratante"]["numero"] != self.contratante:
            raise _gerenciador(
                403,
                "AcessoNegado",
                18,
                "Acesso negado. O identificador (CNPJ) do Contratante informado é diferente do identificador "
                "(CNPJ) do Contratante habilitado no ecommerce.",
            )
        ids = (corpo["pedidoDados"]["idSistema"], corpo["pedidoDados"]["idServico"])
        servico = next((s for s in SERVICOS if (s.id_sistema, s.id_servico) == ids), None)
        if servico is None:
            raise _gerenciador(
                400,
                "EntradaIncorreta",
                52,
                "Identificação do sistema ou serviço inválida. Valor inexistente no catálogo de serviços.",
            )
        if servico.tipo != TipoCaminho(caminho):
            raise _gerenciador(
                400,
                "EntradaIncorreta",
                17,
                f"Esse serviço acionado não é uma funcionalidade do tipo {caminho}.",
            )
        if corpo["contribuinte"]["tipo"] != 2 and servico.id_sistema not in ACEITAM_CPF:
            raise _gerenciador(
                400,
                "EntradaIncorreta",
                43,
                "Contribuinte: o Tipo de inscrição é inválido para este idSistema.",
            )
        autor = corpo["autorPedidoDados"]["numero"]
        contribuinte = corpo["contribuinte"]["numero"]
        if autor != self.contratante and servico is not ENVIAR_TERMO_PROCURADOR:
            token = pedido.headers.get("autenticar_procurador_token")
            if token is None:
                raise _gerenciador(
                    403,
                    "AcessoNegado",
                    19,
                    "Acesso negado. Autor do pedido de dados não é o contratante da solução.",
                )
            if token not in self.tokens_procurador:
                raise _gerenciador(
                    403,
                    "AcessoNegado",
                    20,
                    "Acesso negado. Token de autenticação do procurador ou autor do pedido de dados não "
                    "encontrado ou expirado.",
                )
        if (
            servico.procuracao
            and autor != contribuinte
            and not self.procuracao_universal
            and (autor, contribuinte) not in self.procuracoes
            and not self._procuracao_ecac(contribuinte, autor, servico)
        ):
            raise _gerenciador(
                403,
                "AcessoNegado",
                22,
                # O texto do Serpro traz os dois números; o autor e o contribuinte podem ser CPF, e o simulador
                # devolve só o que não identifica pessoa (CNPJ bem formado ou o tamanho).
                f"Acesso negado. O autor do pedido de dados de número:{cnpj_recebido(autor)} não tem procuração "
                f"autorizada no Portal eCAC para o Contribuinte de número {cnpj_recebido(contribuinte)}.",
            )
        return servico

    def _procuracao_ecac(self, outorgante: str, outorgado: str, servico: Servico) -> bool:
        expira, sistemas = self.servicos.procuracoes_ecac.get((outorgante, outorgado), ("", ()))
        return expira >= self.hoje and bool(set(sistemas) & set(servico.procuracao))

    def _falha(self, id_servico: str) -> Falha | None:
        if self.falhas and self.falhas[0].id_servico == id_servico:
            return self.falhas.popleft()
        return None

    @staticmethod
    def _falhar(falha: Falha) -> httpx.Response:
        if falha.status is None:
            raise httpx.ReadError("conexão encerrada (simulada)")
        return httpx.Response(falha.status, json={"status": falha.status, "mensagens": []})

    @staticmethod
    def _responder(
        corpo: dict[str, Any], status: int, mensagens: list[dict[str, str]], dados: Any = None
    ) -> httpx.Response:
        return httpx.Response(
            status,
            json={
                **corpo,
                "status": status,
                "mensagens": mensagens,
                "dados": None if dados is None else json.dumps(dados, default=float),
            },
        )

    # -- PGDAS-D -----------------------------------------------------------------------------------------------

    def _servico(
        self, servico: Servico, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        tratadores: dict[str, Callable[[str, dict[str, Any]], tuple[list[dict[str, str]], Any]]] = {
            "TRANSDECLARACAO11": self._transmitir,
            "GERARDAS12": self._gerar_das,
            "CONSDECLARACAO13": self._consultar_indice,
            "CONSULTIMADECREC14": self._consultar_ultima,
            "CONSDECREC15": self._consultar_numero,
            "CONSEXTRATO16": self._consultar_extrato,
            "GERARDASCOBRANCA17": self._gerar_das_cobranca,
            "GERARDASPROCESSO18": self._gerar_das_processo,
            "GERARDASAVULSO19": self._gerar_das_avulso,
            **self.tratadores_servicos(),
        }
        return tratadores[servico.id_servico](contribuinte, dados)

    def _transmitir(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        for campo in (
            "cnpjCompleto",
            "pa",
            "indicadorTransmissao",
            "indicadorComparacao",
            "declaracao",
        ):
            if dados.get(campo) is None:
                raise _pgdasd(9, f"Bloco '{campo}' não pode ser nulo.")
        if dados["cnpjCompleto"] != contribuinte:
            raise _pgdasd(
                15, "O CNPJ completo da matriz não é igual ao CNPJ completo no Cadastro CNPJ."
            )
        pa = str(dados["pa"])
        declaracao = dados["declaracao"]
        if int(pa) >= 202611 and not declaracao.get("folhasSalario"):
            raise _pgdasd(
                71, "É necessário informar o valor de folhasSalario a partir do periodo 11/2026."
            )
        anteriores = self.declaracoes.get((contribuinte, pa), [])
        esperado = 2 if anteriores else 1
        if declaracao.get("tipoDeclaracao") != esperado:
            raise _pgdasd(
                41,
                f"O tipo de declaração {declaracao.get('tipoDeclaracao')} não está de acordo com a base de "
                f"dados. O correto é {esperado}.",
            )
        atividades = [
            atividade
            for estabelecimento in declaracao.get("estabelecimentos") or []
            for atividade in estabelecimento.get("atividades") or []
        ]
        for atividade in atividades:
            if atividade.get("idAtividade") not in ATIVIDADES:
                raise _pgdasd(20, f"Campo idAtividade inválido: {atividade.get('idAtividade')}.")
            if Decimal(str(atividade.get("valorAtividade") or 0)) <= 0:
                raise _pgdasd(23, "O valor da atividade deve ser maior que zero")
        receita = Decimal(str(declaracao.get("receitaPaCompetenciaInterno") or 0)) + Decimal(
            str(declaracao.get("receitaPaCompetenciaExterno") or 0)
        )
        if sum((Decimal(str(a["valorAtividade"])) for a in atividades), Decimal(0)) != receita:
            raise _pgdasd(
                21,
                "A soma dos valores das atividades está diferente do valor total de receita do Pa.",
            )
        calculados = self.calcular(dados)
        if dados["indicadorComparacao"]:
            enviados = dados.get("valoresParaComparacao") or []
            if _canonico(enviados) != _canonico(calculados):
                raise _pgdasd(
                    35,
                    "Os valores devidos enviados não são iguais aos valores devidos calculados. Transmissão "
                    f"interrompida. Valores devidos (Tributo:Valor): {_lista(enviados)}. Valores Calculados "
                    f"(Tributo:Valor): {_lista(calculados)}.",
                )
        saida: dict[str, Any] = {
            "idDeclaracao": None,
            "dataHoraTransmissao": None,
            "valoresDevidos": calculados,
            "declaracao": None,
            "recibo": None,
            "notificacaoMaed": None,
            "darf": None,
            "detalhamentoDarfMaed": None,
        }
        if not dados["indicadorTransmissao"]:
            return [SUCESSO], saida
        numero = f"{contribuinte[:8]}{pa}{len(anteriores) + 1:03d}"
        registro = _Declaracao(numero, esperado, self._data_hora(), calculados)
        self.declaracoes.setdefault((contribuinte, pa), []).append(registro)
        saida.update(
            idDeclaracao=numero,
            dataHoraTransmissao=registro.data_hora,
            declaracao=PDF_SIMULADO,
            recibo=PDF_SIMULADO,
        )
        aviso = {
            "codigo": "Aviso-PGDASD-MSG_ISN_033",
            "texto": f"A declaração do período {pa[4:]}/{pa[:4]} da empresa SIMULADA, CNPJ {contribuinte} foi "
            "transmitida com sucesso.",
        }
        return [SUCESSO, aviso], saida

    def _ultima(self, contribuinte: str, periodo: str, mensagem: int) -> _Declaracao:
        anteriores = self.declaracoes.get((contribuinte, periodo))
        if not anteriores:
            raise _pgdasd(mensagem, "Não há declaração transmitida para o período informado.")
        return anteriores[-1]

    def _emitir(
        self, contribuinte: str, periodo: str, total: Decimal, operacao: str
    ) -> tuple[list[dict[str, str]], Any]:
        if total < 10:
            raise _pgdasd(
                66, "O débito tem o valor menor que R$ 10,00. Não será possível a geração."
            )
        das = _Das(
            numero=f"07{self._proximo():015d}",
            cnpj=contribuinte,
            periodo=periodo,
            operacao=operacao,
            data_hora=self._data_hora(),
            total=total,
        )
        self.das[das.numero] = das
        valores = {
            "principal": total,
            "multa": Decimal("0.00"),
            "juros": Decimal("0.00"),
            "total": total,
        }
        return [SUCESSO], [
            {
                "pdf": PDF_SIMULADO,
                "cnpjCompleto": contribuinte,
                "detalhamento": {
                    "periodoApuracao": periodo,
                    "numeroDocumento": das.numero,
                    "dataVencimento": None,
                    "dataLimiteAcolhimento": None,
                    "valores": valores,
                    "observacao1": "DAS SIMULADO",
                    "observacao2": "",
                    "observacao3": "",
                    "composicao": [],
                },
            }
        ]

    @staticmethod
    def _total(valores: list[dict[str, Any]]) -> Decimal:
        return sum((Decimal(str(v["valor"])) for v in valores), Decimal(0))

    def _gerar_das(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        periodo = str(dados.get("periodoApuracao"))
        declaracao = self._ultima(contribuinte, periodo, 5)
        return self._emitir(
            contribuinte, periodo, self._total(declaracao.valores), "Geração de DAS"
        )

    def _gerar_das_cobranca(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        periodo = str(dados.get("periodoApuracao"))
        declaracao = self._ultima(contribuinte, periodo, 70)
        return self._emitir(contribuinte, periodo, self._total(declaracao.valores), "DAS Cobrança")

    def _gerar_das_processo(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        numero = dados.get("numeroProcesso")
        if numero not in self.processos:
            raise _pgdasd(67, f"Não foi encontrado processo com este número: {numero}.")
        return self._emitir(contribuinte, "Diversos", self.processos[numero], "DAS Processo")

    def _gerar_das_avulso(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        periodo = str(dados.get("periodoApuracao"))
        self._ultima(contribuinte, periodo, 69)
        return self._emitir(
            contribuinte, periodo, self._total(dados.get("listaTributos") or []), "DAS Avulso"
        )

    def _consultar_indice(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        ano, periodo = dados.get("anoCalendario"), dados.get("periodoApuracao")
        if ano and periodo:
            raise _pgdasd(6, "Informe apenas um parâmetro de consulta.")
        if not ano and not periodo:
            raise _pgdasd(7, "Informar anoCalendario ou periodoApuracao.")
        periodos = sorted(
            pa
            for (cnpj, pa) in self.declaracoes
            if cnpj == contribuinte and (pa == periodo or pa[:4] == ano)
        )
        if not periodos:
            raise _pgdasd(27, "Não há declaração transmitida para o parâmetro informado.")
        lista = [
            {"periodoApuracao": int(pa), "operacoes": self._operacoes(contribuinte, pa)}
            for pa in periodos
        ]
        if periodo:
            return [SUCESSO], {"anoCalendario": int(periodo[:4]), "periodo": lista[0]}
        return [SUCESSO], {"anoCalendario": int(str(ano)), "periodos": lista}

    def _operacoes(self, contribuinte: str, pa: str) -> list[dict[str, Any]]:
        operacoes: list[dict[str, Any]] = [
            {
                "tipoOperacao": "Original" if declaracao.tipo == 1 else "Retificadora",
                "indiceDeclaracao": {
                    "numeroDeclaracao": declaracao.numero,
                    "dataHoraTransmissao": declaracao.data_hora,
                    "malha": None,
                },
                "indiceDas": None,
            }
            for declaracao in self.declaracoes[(contribuinte, pa)]
        ]
        operacoes += [
            {
                "tipoOperacao": das.operacao,
                "indiceDeclaracao": None,
                "indiceDas": {
                    "numeroDas": das.numero,
                    "dataHoraEmissaoDas": das.data_hora,
                    "dasPago": False,
                },
            }
            for das in self.das.values()
            if das.cnpj == contribuinte and das.periodo == pa
        ]
        return operacoes

    @staticmethod
    def _arquivos(numero: str) -> dict[str, Any]:
        return {
            "numeroDeclaracao": numero,
            "recibo": {"nomeArquivo": f"PGDASD-RECIBO-{numero}.pdf", "pdf": PDF_SIMULADO},
            "declaracao": {"nomeArquivo": f"PGDASD-DECLARACAO-{numero}.pdf", "pdf": PDF_SIMULADO},
            "maed": None,
        }

    def _consultar_ultima(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        declaracao = self._ultima(contribuinte, str(dados.get("periodoApuracao")), 5)
        return [SUCESSO], self._arquivos(declaracao.numero)

    def _consultar_numero(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        numero = dados.get("numeroDeclaracao")
        todas = (
            d
            for (cnpj, _), lista in self.declaracoes.items()
            if cnpj == contribuinte
            for d in lista
        )
        if not any(d.numero == numero for d in todas):
            raise _pgdasd(3, "Não foi encontrada declaração para o número de declaração informado.")
        return [SUCESSO], self._arquivos(str(numero))

    def _consultar_extrato(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[list[dict[str, str]], Any]:
        das = self.das.get(str(dados.get("numeroDas")))
        if das is None or das.cnpj != contribuinte:
            raise _pgdasd(28, "Não foi encontrado DAS para o número de DAS informado.")
        return [SUCESSO], {
            "numeroDas": das.numero,
            "extrato": {"nomeArquivo": f"PGDASD-EXTRATO-{das.numero}.pdf", "pdf": PDF_SIMULADO},
        }


def _canonico(valores: list[dict[str, Any]]) -> list[tuple[int, Decimal]]:
    return sorted((int(v["codigoTributo"]), Decimal(str(v["valor"]))) for v in valores)


def _lista(valores: list[dict[str, Any]]) -> str:
    return " ".join(f"{codigo}:{valor}" for codigo, valor in _canonico(valores))


__all__ = ["PDF_SIMULADO", "Falha", "SimuladorIntegraContador"]
