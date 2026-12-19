"""MIT (Módulo de Inclusão de Tributos) do simulador, pelas páginas de entrada e saída e de mensagens do MIT.

Uma apuração por período pode estar `EM_EDICAO` (2), `ENCERRAMENTO_EM_CURSO` (4) ou `ENCERRADA` (3); o encerramento
é assíncrono: `ENCAPURACAO314` aceita (`MSG_0024`) e `SITUACAOENC315` acompanha. O que as páginas **não** dizem e o
simulador escolhe, declarado:

- o HTTP de "não existem apurações" (`MSG_0025`): 200 com `Aviso` e `dados` nulo, como nos demais sistemas; o motor
  trata também a mesma mensagem como 400 ou 404; o das `EntradaIncorreta-*`: 400;
- `idApuracao` começa em 0 e cresce por contribuinte (os exemplos trazem 0 e 1);
- quantas consultas de situação ainda respondem `ENCERRAMENTO_EM_CURSO` (`encerrando`): o teste decide;
- apuração `EM_EDICAO` do mesmo período é sobrescrita (aviso da página) e sai da lista, e a nova ganha o número
  seguinte; já `ENCERRADA` não impede outra (a página fala em "retificação");
- a tabela de `CONSAPURACAO316` diz que `dadosApuracaoMit` é um array e o exemplo mostra um objeto: o simulador
  segue a tabela; a de `LISTAAPURACOES317` diz `periodoApuracao` String e o exemplo, número: segue a tabela.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from app.integra_contador.simulador_base import Mensagens, Recusa, Saida, mensagem

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.integra_contador.simulador_servicos import EstadoServicos

TEXTO_SITUACAO: Final = {
    1: "EM_EDICAO (com pendências)",
    2: "EM_EDICAO",
    3: "ENCERRADA",
    4: "ENCERRAMENTO_EM_CURSO",
}
EM_EDICAO: Final = (1, 2)
#: Data de encerramento do simulador (AAAAMMDD, sem relógio).
DATA_ENCERRAMENTO: Final = "20270101"


@dataclass
class EstadoMit:
    #: Apurações por contribuinte, na ordem de criação.
    apuracoes: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: Quantas consultas de situação de cada apuração ainda respondem "em curso" antes de `ENCERRADA`.
    encerrando: int = 0
    #: Responde 200 sem o `MSG_0024` de aceite (a página manda conferi-lo antes de dar a apuração por enviada).
    sem_aceite: bool = False


def _recusa(codigo: str, texto: str) -> Recusa:
    return Recusa(400, f"EntradaIncorreta-MIT-{codigo}", texto)


def _sucesso() -> Mensagens:
    return [mensagem("[Sucesso-MIT]", "Requisição efetuada com sucesso.")]


class MitSimulado:
    """Mistura do `ServicosSimulados`: tratadores do MIT."""

    servicos: EstadoServicos

    def tratadores_mit(self) -> dict[str, Callable[[str, dict[str, Any]], Saida]]:
        return {
            "ENCAPURACAO314": self._mit_encerrar,
            "SITUACAOENC315": self._mit_situacao,
            "CONSAPURACAO316": self._mit_consultar,
            "LISTAAPURACOES317": self._mit_listar,
        }

    @property
    def _mit(self) -> EstadoMit:
        return self.servicos.mit

    def _apuracoes_de(self, contribuinte: str) -> list[dict[str, Any]]:
        return self._mit.apuracoes.setdefault(contribuinte, [])

    # -- ENCAPURACAO314 ---------------------------------------------------------------------------------------

    def _mit_encerrar(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        periodo = dados.get("PeriodoApuracao")
        if not isinstance(periodo, dict) or not isinstance(dados.get("DadosIniciais"), dict):
            raise _recusa(
                "MSG_0002", "O Json contém dados inválidos -PeriodoApuracao ou DadosIniciais"
            )
        referencia = f"{periodo['AnoApuracao']}{int(periodo['MesApuracao']):02d}"
        lista = self._apuracoes_de(contribuinte)
        do_periodo = [a for a in lista if a["periodo"] == referencia]
        if any(a["situacao"] == 4 for a in do_periodo):
            raise _recusa(
                "MSG_0036",
                "Existe uma apuração em encerramento do mesmo CNPJ e PA. Aguarde a conclusão do "
                "encerramento antes de enviar uma retificação.",
            )
        identificador = max((a["idApuracao"] for a in lista), default=-1) + 1
        lista[:] = [
            a for a in lista if not (a["periodo"] == referencia and a["situacao"] in EM_EDICAO)
        ]
        protocolo = f"PROTOCOLO-MIT-{contribuinte[:8]}-{identificador}=="
        valor = sum(
            (
                d["ValorDebito"]
                for grupo in (dados.get("Debitos") or {}).values()
                if isinstance(grupo, dict)
                for chave in ("ListaDebitos", "ListaDebitosAposEvento")
                for d in grupo.get(chave) or []
            ),
            0,
        )
        lista.append(
            {
                "periodo": referencia,
                "idApuracao": identificador,
                "situacao": 4,
                "dataEncerramento": "",
                "eventoEspecial": bool(dados.get("ListaEventosEspeciais")),
                "valorTotalApurado": valor,
                "protocolo": protocolo,
                "consultas": 0,
                "dados": dados,
            }
        )
        mensagens = _sucesso()
        if not self._mit.sem_aceite:
            mensagens.append(
                mensagem(
                    "[Sucesso-MIT-MSG_0024]",
                    "A apuração foi enviada para encerramento na DCTFWEB. Se desejar saber o status do "
                    "encerramento, utilize a funcionalidade Consultar Situacao de Encerramento, passando o "
                    "conteúdo do campo protocoloEncerramento devolvido nesta requisição.",
                )
            )
        return mensagens, {"protocoloEncerramento": protocolo, "idApuracao": identificador}

    # -- SITUACAOENC315 ---------------------------------------------------------------------------------------

    def _mit_situacao(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        achada = next(
            (
                a
                for a in self._apuracoes_de(contribuinte)
                if a["protocolo"] == dados.get("protocoloEncerramento")
            ),
            None,
        )
        if achada is None:
            raise _recusa(
                "MSG_0003", "O campo protocoloEncerramento possui valor inválido ou nulo."
            )
        if achada["situacao"] == 4:
            if achada["consultas"] < self._mit.encerrando:
                achada["consultas"] += 1
            else:
                achada["situacao"] = 3
                achada["dataEncerramento"] = DATA_ENCERRAMENTO
        return _sucesso(), {
            "idApuracao": achada["idApuracao"],
            "situacaoApuracao": achada["situacao"],
            "textoSituacao": TEXTO_SITUACAO[achada["situacao"]],
            "avisosDctf": None,
            "dataEncerramento": achada["dataEncerramento"],
        }

    # -- CONSAPURACAO316 e LISTAAPURACOES317 ------------------------------------------------------------------

    def _mit_consultar(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        identificador = dados.get("idApuracao")
        proprias = self._apuracoes_de(contribuinte)
        achada = next((a for a in proprias if a["idApuracao"] == identificador), None)
        if achada is None:
            alheia = any(
                a["idApuracao"] == identificador
                for dono, lista in self._mit.apuracoes.items()
                if dono != contribuinte
                for a in lista
            )
            if alheia:
                raise _recusa(
                    "MSG_0032",
                    f"O {identificador} não corresponde a uma apuração do contribuinte {contribuinte}",
                )
            raise _recusa("MSG_0023", f"Não existe apuração com o número informado:{identificador}")
        return _sucesso(), {
            "situacaoApuracao": achada["situacao"],
            "textoSituacao": TEXTO_SITUACAO[achada["situacao"]],
            "dadosApuracaoMit": [achada["dados"]],
        }

    def _mit_listar(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ano, mes, situacao = (
            dados.get("anoApuracao"),
            dados.get("mesApuracao"),
            dados.get("situacaoApuracao"),
        )
        achadas = [
            a
            for a in self._apuracoes_de(contribuinte)
            if a["periodo"].startswith(str(ano))
            and (mes is None or a["periodo"] == f"{ano}{int(mes):02d}")
            and (situacao is None or a["situacao"] == situacao)
        ]
        if not achadas:
            return [
                mensagem(
                    "[Aviso-MIT-MSG_0025]",
                    f"Não existem apurações para o CNPJ {contribuinte} e ano {ano}.",
                )
            ], None
        return _sucesso(), {
            "Apuracoes": [
                {
                    "periodoApuracao": a["periodo"],
                    "idApuracao": a["idApuracao"],
                    "situacao": a["situacao"],
                    "dataEncerramento": a["dataEncerramento"],
                    "eventoEspecial": a["eventoEspecial"],
                    "valorTotalApurado": a["valorTotalApurado"],
                }
                for a in achadas
            ]
        }


__all__ = ["EstadoMit", "MitSimulado"]
