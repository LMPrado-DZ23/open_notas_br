"""Parcelamentos do Simples Nacional e do MEI no simulador (os oito sistemas), pelas páginas de entrada e saída e de
mensagens do Integra-Parcelamento.

Os cinco serviços de cada sistema têm a mesma entrada; a saída de `OBTERPARC` muda por sistema (nomes da
consolidação e da lista de alterações da dívida, `FORMA_DA_CONSULTA`), com os nomes das tabelas. O que as páginas
**não** dizem e o simulador escolhe, declarado:

- o HTTP dos `Aviso-*` de "nada encontrado" (`ER_E001`, `ER_N006`, `ER_N008` a `ER_N012`): 200 com `dados` nulo, como
  nos demais sistemas; o motor trata também a mesma mensagem como 400 ou 404; o das `EntradaIncorreta-*`: 400;
- a saída de `PARCELASPARAGERAR` segue a **tabela** (`listaParcela`); o exemplo da página traz `listaParcelas`;
- `DETPAGTOPARC` com parcelamento sem a parcela: `ER_N012` se a parcela é do parcelamento (parcela ou pagamento
  conhecidos) e `ER_N010` se não é;
- `ER_N003`, `ER_N005`, `ER_N013` e `ER_N014` (saldo zerado, dia de emissão, primeira parcela) não são simuladas;
- o limite de 6 parcelas em aberto (`ER_N015`; `ER_N016` no PERT e no RELP; a página dos especiais não o tem) vale
  para `PARCELASPARAGERAR` e `GERARDAS`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from app.integra_contador import catalogo
from app.integra_contador.simulador_base import PDF_SIMULADO, Mensagens, Recusa, Saida, mensagem

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.integra_contador.simulador_servicos import EstadoServicos

LIMITE_DE_PARCELAS: Final = 6
#: Código da mensagem do limite de parcelas por sistema (`ER_N015` ou `ER_N016`); os especiais não têm.
CODIGO_DO_LIMITE: Final = {
    "PARCSN": "ER_N015",
    "PARCSN-ESP": None,
    "PERTSN": "ER_N016",
    "RELPSN": "ER_N016",
    "PARCMEI": "ER_N015",
    "PARCMEI-ESP": None,
    "PERTMEI": "ER_N016",
    "RELPMEI": "ER_N016",
}
#: Por sistema: nome da lista de alterações da dívida e campos da `consolidacaoOriginal` (tabelas de `OBTERPARC`).
_ORDINARIO: Final = (
    "alteracoesDivida",
    (
        "valorTotalConsolidado",
        "quantidadeParcelas",
        "primeiraParcela",
        "parcelaBasica",
        "dataConsolidacao",
        "detalhesConsolidacao",
    ),
)
FORMA_DA_CONSULTA: Final = {
    "PARCSN": _ORDINARIO,
    "PARCSN-ESP": _ORDINARIO,
    "PARCMEI": _ORDINARIO,
    "PARCMEI-ESP": _ORDINARIO,
    "PERTSN": (
        "alteracoesDivida",
        (
            "valorTotalConsolidadoDaEntrada",
            "parcelasRemanescentes",
            "parcelaBasicaDaEntrada",
            "dataConsolidacao",
            "valorConsolidadoDaDivida",
            "detalhesConsolidacao",
        ),
    ),
    "RELPSN": (
        "alteracoesDivida",
        (
            "valorTotalConsolidadoDaEntrada",
            "dataConsolidacao",
            "parcelaDeEntrada",
            "quantidadeParcelasDeEntrada",
            "valorConsolidadoDivida",
            "detalhesConsolidacao",
        ),
    ),
    "PERTMEI": (
        "consolidacoesRestanteDivida",
        (
            "valorTotalConsolidadoDaEntrada",
            "quantidadeParcelasDaEntrada",
            "parcelaBasicaDaEntrada",
            "dataConsolidacao",
            "valorTotalConsolidadoDaDivida",
            "detalhesConsolidacao",
        ),
    ),
    "RELPMEI": (
        "alteracoesDividas",
        (
            "valorTotalConsolidadoDeEntrada",
            "quantidadeParcelasDeEntrada",
            "parcelaDeEntrada",
            "dataConsolidacao",
            "detalhesConsolidacao",
        ),
    ),
}
_TEXTOS: Final = {
    "ER_E001": "Não há parcelamento ativo para o contribuinte.",
    "ER_N006": (
        "A parcela {0} está indisponível para impressão devido a um dos seguintes motivos: 1- A parcela não "
        "existe no parcelamento; 2- Já existe pagamento para a parcela ou 3- É uma parcela de um mês futuro "
        "ainda não disponível."
    ),
    "ER_N007": (
        "Esta funcionalidade não requer nenhuma informação no campo dados. Remova e envie novamente a "
        "requisição."
    ),
    "ER_N008": "Não foram encontradas parcelas para emissão.",
    "ER_N009": "Não existe parcelamento para o numeroParcelamento informado.",
    "ER_N010": (
        "A parcela {0} informada não é uma parcela válida para consulta de pagamento do parcelamento {1}."
    ),
    "ER_N011": "Não existe parcelamento com o número informado.",
    "ER_N012": "Não existe pagamento para o anoMesParcela e numeroParcelamento informados.",
    "ER_LIMITE": (
        "O Integra Contador Parcelamento possui o limite de 6 parcelas e este parcelamento possui {0} "
        "parcelas. Utilize o sistema na WEB para obter a guia."
    ),
}


@dataclass
class EstadoParcelamentos:
    """Parcelamentos por sistema e contribuinte, do mais antigo ao mais recente."""

    parcelamentos: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=dict)

    def semear(
        self,
        sistema: str,
        contribuinte: str,
        numero: int,
        *,
        ativo: bool = True,
        parcelas: tuple[tuple[int, float], ...] = (),
        pagamentos: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        """Põe um parcelamento (o teste declara o que a Receita já tem): `parcelas` são as disponíveis para o DAS,
        `pagamentos` os meses (AAAAMM) já pagos, da parcela 1 em diante, com o detalhe da página."""
        registro = {
            "numero": numero,
            "dataDoPedido": 20260102,
            "situacao": "Ativo" if ativo else "Encerrado a Pedido do Contribuinte",
            "dataDaSituacao": 20260102,
            "ativo": ativo,
            "parcelas": list(parcelas),
            "pagamentos": {
                mes: _detalhe_do_pagamento(numero, mes, parcela)
                for parcela, mes in enumerate(pagamentos, start=1)
            },
        }
        self.parcelamentos.setdefault((sistema, contribuinte), []).append(registro)
        return registro


def _detalhe_do_pagamento(numero: int, mes: int, parcela: int) -> dict[str, Any]:
    return {
        "numeroDas": f"07{numero:015d}",
        "dataVencimento": mes * 100 + 20,
        "paDasGerado": mes,
        "geradoEm": f"{mes}15125856",
        "numeroParcelamento": f"{numero:04d}",
        "numeroParcela": str(parcela),
        "dataLimiteAcolhimento": mes * 100 + 29,
        "pagamentoDebitos": [
            {
                "paDebito": mes,
                "processo": "",
                "discriminacoesDebito": [
                    {
                        "tributo": "IRPJ",
                        "principal": 17.68,
                        "multa": 3.54,
                        "juros": 2.12,
                        "total": 23.34,
                        "enteFederadoDestino": "União",
                    }
                ],
            }
        ],
        "dataPagamento": mes * 100 + 20,
        "bancoAgencia": "0/49",
        "valorPagoArrecadacao": 23.34,
    }


def _detalhes_da_consolidacao() -> list[dict[str, Any]]:
    return [
        {
            "periodoApuracao": 202511,
            "vencimento": 20251221,
            "numeroProcesso": "",
            "saldoDevedorOriginal": 2296.8,
            "valorAtualizado": 2803.42,
        }
    ]


class ParcelamentosSimulados:
    """Mistura do `ServicosSimulados`: tratadores dos oito sistemas de parcelamento."""

    servicos: EstadoServicos

    def tratadores_parcelamentos(self) -> dict[str, Callable[[str, dict[str, Any]], Saida]]:
        tratadores: dict[str, Callable[[str, dict[str, Any]], Saida]] = {}
        for sistema, servicos in catalogo.PARCELAMENTOS.items():
            for servico, metodo in (
                (servicos.pedidos, self._parc_pedidos),
                (servicos.obter, self._parc_obter),
                (servicos.parcelas, self._parc_parcelas),
                (servicos.detalhe, self._parc_detalhe),
                (servicos.gerar_das, self._parc_emitir),
            ):
                tratadores[servico.id_servico] = _ligar(metodo, sistema)
        return tratadores

    @property
    def _parc(self) -> EstadoParcelamentos:
        return self.servicos.parcelamentos

    @staticmethod
    def _parc_sucesso(sistema: str) -> Mensagens:
        return [mensagem(f"[Sucesso-{sistema}]", "Requisição efetuada com sucesso.")]

    @staticmethod
    def _parc_aviso(sistema: str, codigo: str, *partes: Any) -> Saida:
        return [mensagem(f"[Aviso-{sistema}-{codigo}]", _TEXTOS[codigo].format(*partes))], None

    def _parc_do(self, sistema: str, contribuinte: str) -> list[dict[str, Any]]:
        return self._parc.parcelamentos.get((sistema, contribuinte), [])

    def _parc_achar(self, sistema: str, contribuinte: str, numero: Any) -> dict[str, Any] | None:
        return next(
            (p for p in self._parc_do(sistema, contribuinte) if p["numero"] == numero), None
        )

    def _parc_ativo(self, sistema: str, contribuinte: str) -> dict[str, Any] | None:
        return next((p for p in reversed(self._parc_do(sistema, contribuinte)) if p["ativo"]), None)

    @staticmethod
    def _parc_sem_entrada(sistema: str, dados: dict[str, Any]) -> None:
        if dados:
            raise Recusa(400, f"[EntradaIncorreta-{sistema}-ER_N007]", _TEXTOS["ER_N007"])

    @staticmethod
    def _parc_limite(sistema: str, ativo: dict[str, Any]) -> None:
        codigo = CODIGO_DO_LIMITE[sistema]
        if codigo is not None and len(ativo["parcelas"]) > LIMITE_DE_PARCELAS:
            raise Recusa(
                400,
                f"[EntradaIncorreta-{sistema}-{codigo}]",
                _TEXTOS["ER_LIMITE"].format(len(ativo["parcelas"])),
            )

    # -- PEDIDOSPARC -----------------------------------------------------------------------------------------

    def _parc_pedidos(self, sistema: str, contribuinte: str, dados: dict[str, Any]) -> Saida:
        self._parc_sem_entrada(sistema, dados)
        lista = self._parc_do(sistema, contribuinte)
        if not lista:
            return self._parc_aviso(sistema, "ER_E001")
        campos = ("numero", "dataDoPedido", "situacao", "dataDaSituacao")
        return self._parc_sucesso(sistema), {
            "parcelamentos": [{c: p[c] for c in campos} for p in lista]
        }

    # -- OBTERPARC -------------------------------------------------------------------------------------------

    def _parc_obter(self, sistema: str, contribuinte: str, dados: dict[str, Any]) -> Saida:
        parcelamento = self._parc_achar(sistema, contribuinte, dados.get("numeroParcelamento"))
        if parcelamento is None:
            return self._parc_aviso(sistema, "ER_N009")
        chave_alteracoes, campos = FORMA_DA_CONSULTA[sistema]
        consolidacao = {
            campo: _detalhes_da_consolidacao() if campo == "detalhesConsolidacao" else 1
            for campo in campos
        }
        consolidacao["dataConsolidacao"] = 20260102124844
        return self._parc_sucesso(sistema), {
            "numero": parcelamento["numero"],
            "dataDoPedido": parcelamento["dataDoPedido"],
            "situacao": parcelamento["situacao"],
            "dataDaSituacao": parcelamento["dataDaSituacao"],
            "consolidacaoOriginal": consolidacao,
            chave_alteracoes: [],
            "demonstrativoPagamentos": [
                {
                    "mesDaParcela": mes,
                    "vencimentoDoDas": detalhe["dataVencimento"],
                    "dataDeArrecadacao": detalhe["dataPagamento"],
                    "valorPago": detalhe["valorPagoArrecadacao"],
                }
                for mes, detalhe in sorted(parcelamento["pagamentos"].items())
            ],
        }

    # -- PARCELASPARAGERAR e GERARDAS -------------------------------------------------------------------------

    def _parc_parcelas(self, sistema: str, contribuinte: str, dados: dict[str, Any]) -> Saida:
        self._parc_sem_entrada(sistema, dados)
        ativo = self._parc_ativo(sistema, contribuinte)
        if ativo is None:
            return self._parc_aviso(sistema, "ER_E001")
        if not ativo["parcelas"]:
            return self._parc_aviso(sistema, "ER_N008")
        self._parc_limite(sistema, ativo)
        return self._parc_sucesso(sistema), {
            "listaParcela": [{"parcela": mes, "valor": valor} for mes, valor in ativo["parcelas"]]
        }

    def _parc_emitir(self, sistema: str, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ativo = self._parc_ativo(sistema, contribuinte)
        if ativo is None:
            return self._parc_aviso(sistema, "ER_E001")
        self._parc_limite(sistema, ativo)
        parcela = dados.get("parcelaParaEmitir")
        if parcela not in [mes for mes, _ in ativo["parcelas"]]:
            return self._parc_aviso(sistema, "ER_N006", parcela)
        return self._parc_sucesso(sistema), {"docArrecadacaoPdfB64": PDF_SIMULADO}

    # -- DETPAGTOPARC ----------------------------------------------------------------------------------------

    def _parc_detalhe(self, sistema: str, contribuinte: str, dados: dict[str, Any]) -> Saida:
        numero, mes = dados.get("numeroParcelamento"), dados.get("anoMesParcela")
        parcelamento = self._parc_achar(sistema, contribuinte, numero)
        if parcelamento is None:
            return self._parc_aviso(sistema, "ER_N011")
        if mes in parcelamento["pagamentos"]:
            return self._parc_sucesso(sistema), parcelamento["pagamentos"][mes]
        conhecidas = {m for m, _ in parcelamento["parcelas"]}
        if mes in conhecidas:
            return self._parc_aviso(sistema, "ER_N012")
        return self._parc_aviso(sistema, "ER_N010", mes, numero)


def _ligar(
    metodo: Callable[[str, str, dict[str, Any]], Saida], sistema: str
) -> Callable[[str, dict[str, Any]], Saida]:
    def tratador(contribuinte: str, dados: dict[str, Any]) -> Saida:
        return metodo(sistema, contribuinte, dados)

    return tratador


__all__ = ["EstadoParcelamentos", "ParcelamentosSimulados"]
