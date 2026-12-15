"""Serviços do simulador além do PGDAS-D: procurações, Autentica Procurador, regime de apuração e DEFIS.

Cada tratador segue a página de entrada e saída e a página de mensagens do serviço (arquivo de páginas
`F-IC-DOC-PAGINAS-20261213`), com os códigos como a página os grafa (entre colchetes quando ela usa colchetes).
O que as páginas **não** dizem e o simulador escolhe, declarado:

- o HTTP das mensagens `Aviso-*` de "nada encontrado" (`Aviso-REGIME-MSG_ISN_055/057`, `Aviso-DEFIS-MSG_0042/0044`,
  `Aviso-PROCURACOES-40400`): 200 com `dados` nulo. O motor trata também a mesma mensagem com 404;
- o HTTP das `EntradaIncorreta-*` e `NãoAutorizado-*` de serviço: 400, como no PGDAS-D;
- o token do procurador vale até a meia-noite do dia seguinte num calendário sintético (sem relógio): a validade
  devolvida é `2099-01-02T00:00:00`, para o teste não depender da data da máquina.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.integra_contador import catalogo
from app.integra_contador.simulador_base import PDF_SIMULADO, Mensagens, Recusa, Saida, mensagem

#: Validade sintética do token do procurador (ver o docstring do módulo).
EXPIRACAO_TERMO = "2099-01-02T00:00:00"
EXPIRES_TERMO = "Fri, 02 Jan 2099 03:00:00 GMT"
#: Todos os nomes de procuração do e-CAC dos serviços do catálogo do motor.
SISTEMAS_ECAC: tuple[str, ...] = tuple(
    sorted({nome for s in catalogo.SERVICOS for nome in s.procuracao})
)


def _recusa(sistema: str, codigo: str, texto: str, status: int = 400) -> Recusa:
    return Recusa(status, f"[EntradaIncorreta-{sistema}-{codigo}]", texto)


@dataclass
class _Termo:
    token: str
    autor: str


@dataclass
class EstadoServicos:
    """Estado em memória dos serviços além do PGDAS-D, por contratante."""

    #: (outorgante, outorgado) → (dtexpiracao AAAAMMDD, sistemas). Sem entrada: vale `procuracao_universal` ou o
    #: par em `procuracoes` (todos os sistemas, sem vencimento).
    procuracoes_ecac: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = field(
        default_factory=dict
    )
    termos: dict[str, _Termo] = field(default_factory=dict)
    regimes: dict[tuple[str, int], dict[str, Any]] = field(default_factory=dict)
    defis: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


class ServicosSimulados:
    """Mistura do `SimuladorIntegraContador`: os tratadores por `idServico` e o estado deles."""

    contratante: str
    procuracoes: set[tuple[str, str]]
    procuracao_universal: bool
    tokens_procurador: set[str]
    servicos: EstadoServicos
    _data_hora: Callable[[], str]
    _proximo: Callable[[], int]

    def tratadores_servicos(self) -> dict[str, Callable[[str, dict[str, Any]], Saida]]:
        return {
            "OBTERPROCURACAO41": self._obter_procuracao,
            "CONSULTARANOSCALENDARIOS102": self._regime_anos,
            "CONSULTAROPCAOREGIME103": self._regime_opcao,
            "CONSULTARRESOLUCAO104": self._regime_resolucao,
            "EFETUAROPCAOREGIME101": self._regime_efetuar,
            "TRANSDECLARACAO141": self._defis_transmitir,
            "CONSDECLARACAO142": self._defis_declaracoes,
            "CONSULTIMADECREC143": self._defis_ultima,
            "CONSDECREC144": self._defis_por_id,
        }

    # -- Autentica Procurador (tratado à parte: devolve 304 com cabeçalhos) -----------------------------------

    def enviar_termo(
        self, autor: str, dados: dict[str, Any]
    ) -> tuple[int, Mensagens, Any, dict[str, str]]:
        xml = dados.get("xml")
        if not xml:
            raise Recusa(
                400,
                "[EntradaIncorreta-AUTENTICAPROCURADOR-002]",
                "Parâmetros de entrada inválidos. Campo xml nulo, vazio ou não encontrado.",
            )
        try:
            conteudo = base64.b64decode(str(xml), validate=True)
        except ValueError:
            raise Recusa(
                400,
                "[EntradaIncorreta-AUTENTICAPROCURADOR-020]",
                "A string fornecida do xml não é uma base64 válida.",
            ) from None
        if b"<termoDeAutorizacao" not in conteudo:
            raise Recusa(
                400,
                "[EntradaIncorreta-AUTENTICAPROCURADOR-019]",
                "Layout do XML inválido: tag raiz deve ser termoDeAutorizacao.",
            )
        chave = hashlib.sha256(conteudo).hexdigest()
        if chave in self.servicos.termos:
            termo = self.servicos.termos[chave]
            return (
                304,
                [],
                None,
                {
                    "cache-control": "termo_autorizacao",
                    "etag": f'"autenticar_procurador_token:{termo.token}"',
                    "expires": EXPIRES_TERMO,
                },
            )
        token = f"{self._proximo():08d}-simulado"
        self.servicos.termos[chave] = _Termo(token, autor)
        self.tokens_procurador.add(token)
        return (
            200,
            [mensagem("[Sucesso-AUTENTICAPROCURADOR]", "Requisição efetuada com sucesso.")],
            {"autenticar_procurador_token": token, "data_hora_expiracao": EXPIRACAO_TERMO},
            {},
        )

    # -- Procurações ---------------------------------------------------------------------------------------

    def _obter_procuracao(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        for papel in ("outorgante", "outorgado"):
            tipo = f"tipo{papel[0].upper()}{papel[1:]}"
            if not dados.get(papel) or dados.get(tipo) not in ("1", "2"):
                raise Recusa(
                    400, "[EntrataIncorreta-PROCURACOES-40007]", f"Tipo Ni do {papel} inválido!"
                )
        if dados["outorgante"] != contribuinte:
            raise Recusa(
                403, "[AcessoNegado-PROCURACOES-40300]", "Outorgante diferente do Contribuinte."
            )
        par = (str(dados["outorgante"]), str(dados["outorgado"]))
        if par in self.servicos.procuracoes_ecac:
            expira, sistemas = self.servicos.procuracoes_ecac[par]
        elif self.procuracao_universal or (par[1], par[0]) in self.procuracoes:
            expira, sistemas = "20991231", SISTEMAS_ECAC
        else:
            return [mensagem("[Aviso-PROCURACOES-40400]", "Não possui procuração ativa.")], None
        return [
            mensagem("[Sucesso-PROCURACOES]", "Requisição efetuada com sucesso."),
            mensagem(
                "[Aviso-PROCURACOES-20001]",
                "Uma ou mais procurações foram retornadas com sucesso.",
            ),
        ], [{"dtexpiracao": expira, "nrsistemas": len(sistemas), "sistemas": list(sistemas)}]

    # -- Regime de apuração ----------------------------------------------------------------------------------

    @staticmethod
    def _sucesso_regime() -> Mensagens:
        return [mensagem("[Sucesso-REGIME]", "Requisição efetuada com sucesso.")]

    @staticmethod
    def _ano(dados: dict[str, Any], campo: str) -> int:
        valor = dados.get(campo)
        if valor is None:
            raise _recusa("REGIME", "MSG_ISN_058", f"Não foi informado o parâmetro {campo}.")
        ano = int(valor)
        if not 2010 <= ano <= 2099:
            raise _recusa("REGIME", "MSG_ISN_056", "Ano Calendário deve estar entre 2010 e 2099.")
        return ano

    def _regime_anos(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        anos = sorted(
            (ano for (cnpj, ano) in self.servicos.regimes if cnpj == contribuinte), reverse=True
        )
        if not anos:
            return [
                mensagem(
                    "[Aviso-REGIME-MSG_ISN_055]",
                    "Não foram encontradas opções efetivadas para este CNPJ.",
                )
            ], None
        return self._sucesso_regime(), [
            {
                "anoCalendario": ano,
                "regimeApurado": self.servicos.regimes[(contribuinte, ano)]["regimeEscolhido"],
            }
            for ano in anos
        ]

    def _regime_opcao(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ano = self._ano(dados, "anoCalendario")
        opcao = self.servicos.regimes.get((contribuinte, ano))
        if opcao is None:
            return [
                mensagem(
                    "[Aviso-REGIME-MSG_ISN_057]",
                    "Não foi encontrada opção de regime para o ano informado.",
                )
            ], None
        return self._sucesso_regime(), opcao

    def _regime_resolucao(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        self._ano(dados, "anoCalendario")
        return self._sucesso_regime(), {"textoResolucao": PDF_SIMULADO}

    def _regime_efetuar(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ano = self._ano(dados, "anoOpcao")
        tipo, descritivo = dados.get("tipoRegime"), dados.get("descritivoRegime")
        if tipo not in (0, 1):
            raise _recusa("REGIME", "MSG_ISN_060", "O campo tipoRegime deve ser 0 ou 1.")
        if descritivo not in ("COMPETENCIA", "CAIXA"):
            raise _recusa(
                "REGIME",
                "MSG_ISN_049",
                "O campo descritivoRegime deve ter uma das duas entradas: COMPETENCIA ou CAIXA.",
            )
        if ("CAIXA" if tipo == 1 else "COMPETENCIA") != descritivo:
            raise _recusa(
                "REGIME",
                "MSG_ISN_053",
                f"O campo descritivoRegime está como {descritivo} mas o tipoRegime está como {tipo}.",
            )
        if dados.get("deAcordoResolucao") is not True:
            raise _recusa(
                "REGIME",
                "MSG_ISN_051",
                "O campo deAcordoResolucao está ausente ou false. Não será efetivada a opção de regime até "
                "que ele seja enviado como true.",
            )
        existente = self.servicos.regimes.get((contribuinte, ano))
        if existente is not None:
            return [
                mensagem(
                    "[Aviso-REGIME-MSG_ISN_052]",
                    "Opção pelo regime de apuração de receitas já realizada.",
                )
            ], existente
        opcao = {
            "cnpjMatriz": contribuinte,
            "anoCalendario": ano,
            "regimeEscolhido": descritivo,
            "dataHoraOpcao": int(self._data_hora()),
            "demonstrativoPdf": PDF_SIMULADO,
            "textoResolucao": PDF_SIMULADO if descritivo == "CAIXA" else None,
        }
        self.servicos.regimes[(contribuinte, ano)] = opcao
        return [
            mensagem(
                "[Sucesso-REGIME-MSG_ISN_054]",
                "Opção pelo regime de apuração de receitas realizada com sucesso.",
            )
        ], opcao

    # -- DEFIS ---------------------------------------------------------------------------------------------

    @staticmethod
    def _sucesso_defis() -> Mensagens:
        return [mensagem("[Sucesso-DEFIS]", "Requisição efetuada com sucesso.")]

    def _defis_transmitir(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ano = dados.get("ano")
        empresa = dados.get("empresa")
        if not isinstance(ano, int) or not isinstance(empresa, dict):
            raise _recusa("DEFIS", "MSG_0038", "O Json contém dados inválidos.", status=400)
        socios = empresa.get("socios") or []
        participacao = sum(
            (Decimal(str(s.get("participacaoCapitalSocial", 0))) for s in socios), Decimal(0)
        ) + Decimal(str(empresa.get("participacaoCotasTesouraria") or 0))
        if participacao != 100:
            raise _recusa(
                "DEFIS",
                "MSG_0026",
                "A soma da participação dos sócios no capital social da empresa, incluindo cotas em "
                "tesouraria, é diferente de 100,00%.",
            )
        for estabelecimento in empresa.get("estabelecimentos") or []:
            parcelas = (
                "aquisicoesMercadoInterno",
                "importacoes",
                "totalEntradasPorTransferencia",
                "totalDevolucoesVendas",
            )
            soma = sum((Decimal(str(estabelecimento.get(c, 0))) for c in parcelas), Decimal(0))
            if Decimal(str(estabelecimento.get("totalEntradas", 0))) < soma:
                raise _recusa(
                    "DEFIS",
                    "MSG_0028",
                    "Campo totalEntradas deve ser maior ou igual à soma dos campos: "
                    "aquisicoesMercadoInterno, importacoes, totalEntradasPorTransferencia e "
                    "totalDevolucoesVendas.",
                )
        anteriores = [
            d for d in self.servicos.defis.get(contribuinte, []) if d["anoCalendario"] == ano
        ]
        especial = dados.get("situacaoEspecial") is not None
        tipo = (3 if especial else 1) + (1 if anteriores else 0)
        id_defis = f"{contribuinte[:8]}{ano}{len(anteriores) + 1:03d}"
        self.servicos.defis.setdefault(contribuinte, []).append(
            {
                "anoCalendario": ano,
                "idDefis": id_defis,
                "tipo": tipo,
                "dataHora": self._data_hora(),
            }
        )
        return self._sucesso_defis(), {
            "declaracaoPdf": PDF_SIMULADO,
            "reciboPdf": PDF_SIMULADO,
            "idDefis": id_defis,
        }

    def _defis_declaracoes(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        if dados:
            raise _recusa(
                "DEFIS",
                "MSG_0043",
                "O campo dado não deve possuir nenhum valor. Este serviço consulta todas as declarações "
                "transmitidas dentro do período não decadente e não é permitido usar parâmetros.",
            )
        declaracoes = self.servicos.defis.get(contribuinte, [])
        if not declaracoes:
            return [
                mensagem(
                    "[Aviso-DEFIS-MSG_0044]", "Não foram encontradas declarações transmitidas."
                )
            ], None
        return self._sucesso_defis(), list(declaracoes)

    def _defis_ultima(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ano = dados.get("ano")
        do_ano = [d for d in self.servicos.defis.get(contribuinte, []) if d["anoCalendario"] == ano]
        if not do_ano:
            return [
                mensagem(
                    "[Aviso-DEFIS-MSG_0042]", "Não há declaração transmitida para o ano calendário."
                )
            ], None
        return self._sucesso_defis(), {
            "declaracaoPdf": PDF_SIMULADO,
            "reciboPdf": PDF_SIMULADO,
            "idDefis": do_ano[-1]["idDefis"],
        }

    def _defis_por_id(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        id_defis = str(dados.get("idDefis"))
        todas = {d["idDefis"] for lista in self.servicos.defis.values() for d in lista}
        proprias = {d["idDefis"] for d in self.servicos.defis.get(contribuinte, [])}
        if id_defis in todas - proprias:
            raise Recusa(
                400,
                "[NãoAutorizado-DEFIS-MSG_0016]",
                "O idDefis não é uma declaração do contribuinte.",
            )
        if id_defis not in proprias:
            return [
                mensagem(
                    "[Aviso-DEFIS-MSG_0045]",
                    "Não foi encontrada declaração para o idDefis informado.",
                )
            ], None
        return self._sucesso_defis(), {"declaracaoPdf": PDF_SIMULADO, "reciboPdf": PDF_SIMULADO}


__all__ = ["EXPIRACAO_TERMO", "SISTEMAS_ECAC", "EstadoServicos", "ServicosSimulados"]
