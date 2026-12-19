"""DCTFWeb do simulador, pelas páginas de entrada e saída e de mensagens do Integra-DCTFWeb.

Uma declaração por referência (categoria, PA, dia, processo e obra) tem situação `ATIVA` (transmitida) ou
`EM_ANDAMENTO`; o serviço age sobre a mais recente, ou sobre a do `numeroReciboEntrega`. O que as páginas **não**
dizem e o simulador escolhe, declarado:

- o HTTP de "não encontrada" (`MG08`, `RELAT00`): 200 com `Aviso` e `dados` nulo, como nos demais sistemas; o motor
  trata também a mesma mensagem como 400 ou 404;
- o HTTP das `EntradaIncorreta-*` (`MG09`, `MG10`, `APIGUIA*`, `GUIA*`, `TRANS*`): 400;
- o conteúdo do XML: a minuta é sintética (`ProcDctf` com `ConteudoDeclaracao`); a conferência da assinatura se
  limita a "o XML sem o `Signature` é a minuta gerada" (`TRANS04`) e a existir minuta gerada (`TRANS07`);
- XML sem `Signature`: `TRANS17` (a minuta pura nunca transmite); o conteúdo do XML sem a assinatura é conferido
  só depois;
- guia de declaração em andamento sobre declaração já ativa: `MG08`, porque a página só fala de "em andamento".
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from app.integra_contador.simulador_base import PDF_SIMULADO, Mensagens, Recusa, Saida, mensagem

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.integra_contador.simulador_servicos import EstadoServicos

CATEGORIAS: Final = {
    "GERAL_MENSAL": 40,
    "GERAL_13o_SALARIO": 41,
    "AFERICAO": 44,
    "ESPETACULO_DESPORTIVO": 45,
    "RECLAMATORIA_TRABALHISTA": 46,
    "PF_MENSAL": 50,
    "PF_13o_SALARIO": 51,
}
SISTEMAS_DE_ORIGEM: Final = frozenset({1, 5, 6, 7, 8})
_ASSINATURA: Final = re.compile(rb"<(?:ds:)?Signature\b.*?</(?:ds:)?Signature>", re.DOTALL)
Chave = tuple[str, int, str, str, str, str, str]


def chave_da_declaracao(contribuinte: str, referencia: dict[str, Any]) -> Chave:
    """Contribuinte, categoria (código), ano, mês, dia, processo e obra: o que identifica a declaração."""
    categoria = referencia["categoria"]
    return (
        contribuinte,
        CATEGORIAS[categoria] if isinstance(categoria, str) else int(categoria),
        str(referencia["anoPA"]),
        str(referencia.get("mesPA") or ""),
        str(referencia.get("diaPA") or ""),
        str(referencia.get("numProcReclamatoria") or ""),
        str(referencia.get("cnoAfericao") or ""),
    )


@dataclass
class EstadoDctfweb:
    """Declarações do mais antigo ao mais recente, por referência."""

    declaracoes: dict[Chave, list[dict[str, Any]]] = field(default_factory=dict)

    def semear(
        self,
        contribuinte: str,
        referencia: dict[str, Any],
        *,
        ativa: bool,
        recibo: int = 1,
        saldo: int = 100,
    ) -> dict[str, Any]:
        """Põe uma declaração na referência (o teste declara o que a Receita já tem)."""
        declaracao = {
            "situacao": "ATIVA" if ativa else "EM_ANDAMENTO",
            "recibo": recibo,
            "saldo": saldo,
            "xml_gerado": None,
            "xml_assinado": None,
        }
        self.declaracoes.setdefault(chave_da_declaracao(contribuinte, referencia), []).append(
            declaracao
        )
        return declaracao


def _recusa(codigo: str, texto: str) -> Recusa:
    return Recusa(400, f"EntradaIncorreta-DCTFWEB-{codigo}", texto)


def _aviso(codigo: str, texto: str) -> Saida:
    return [mensagem(f"Aviso-DCTFWEB-{codigo}", texto)], None


def _executado(texto: str) -> Mensagens:
    return [
        mensagem("Aviso-DCTFWEB-MG11", texto),
        mensagem("Sucesso-DCTFWEB-MG00", "Requisição efetuada com sucesso"),
    ]


class DctfwebSimulada:
    """Mistura do `ServicosSimulados`: tratadores da DCTFWeb."""

    servicos: EstadoServicos
    _proximo: Callable[[], int]

    def tratadores_dctfweb(self) -> dict[str, Callable[[str, dict[str, Any]], Saida]]:
        return {
            "CONSRECIBO32": self._dctf_recibo,
            "CONSDECCOMPLETA33": self._dctf_completa,
            "CONSXMLDECLARACAO38": self._dctf_xml,
            "GERARGUIA31": self._dctf_guia,
            "GERARGUIAANDAMENTO313": self._dctf_guia_andamento,
            "TRANSDECLARACAO310": self._dctf_transmitir,
        }

    @property
    def _dctf(self) -> EstadoDctfweb:
        return self.servicos.dctfweb

    def _mais_recente(self, contribuinte: str, dados: dict[str, Any]) -> dict[str, Any] | None:
        lista = self._dctf.declaracoes.get(chave_da_declaracao(contribuinte, dados), [])
        recibo = dados.get("numeroReciboEntrega")
        if recibo is None:
            return lista[-1] if lista else None
        for declaracao in lista:
            if declaracao["recibo"] == recibo:
                return declaracao
        raise _recusa(
            "MG09", "Dados informados não correspondem aos da declaração com este número recibo."
        )

    def _transmitida(self, contribuinte: str, dados: dict[str, Any]) -> dict[str, Any] | Saida:
        """A declaração ativa a relatar, ou a resposta "não há"; em andamento é `MG10`."""
        atual = self._mais_recente(contribuinte, dados)
        if atual is None:
            return _aviso(
                "RELAT00", "Não foi encontrada declaração ativa para a geração do relatório"
            )
        if atual["situacao"] != "ATIVA":
            raise _recusa(
                "MG10",
                'A declaração mais recente está na situação "Em Andamento", incompatível com a execução '
                'da funcionalidade. Favor informar o "numeroReciboEntrega" para identificar a declaração '
                "transmitida.",
            )
        return atual

    # -- CONSRECIBO32 e CONSDECCOMPLETA33 --------------------------------------------------------------------

    def _relatorio(self, contribuinte: str, dados: dict[str, Any], texto: str) -> Saida:
        atual = self._transmitida(contribuinte, dados)
        if isinstance(atual, tuple):
            return atual
        return _executado(texto), {"PDFByteArrayBase64": PDF_SIMULADO}

    def _dctf_recibo(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        return self._relatorio(
            contribuinte, dados, "Relatório de Recibo de Declaração executado com sucesso."
        )

    def _dctf_completa(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        return self._relatorio(
            contribuinte, dados, "Relatório de Declaração Completa executado com sucesso."
        )

    # -- CONSXMLDECLARACAO38 ---------------------------------------------------------------------------------

    def _dctf_xml(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        atual = self._mais_recente(contribuinte, dados)
        if atual is None:
            return _aviso("MG08", "Não foi encontrada Declaração com os dados informados.")
        if atual["situacao"] == "ATIVA":
            xml = atual["xml_assinado"] or base64.b64encode(b"<ProcDctf/>").decode()
        else:
            referencia = "-".join(map(str, chave_da_declaracao(contribuinte, dados)[1:]))
            atual["xml_gerado"] = (
                f'<ProcDctf><ConteudoDeclaracao Id="id_{atual["recibo"]}">{referencia}'
                "</ConteudoDeclaracao></ProcDctf>"
            )
            xml = base64.b64encode(atual["xml_gerado"].encode()).decode()
        return _executado("Gerador Minuta XML Declaração executado com sucesso."), {
            "XMLStringBase64": xml
        }

    # -- GERARGUIA31 e GERARGUIAANDAMENTO313 -----------------------------------------------------------------

    @staticmethod
    def _conferir_origens(dados: dict[str, Any]) -> None:
        invalidos = [i for i in dados.get("idsSistemaOrigem") or [] if i not in SISTEMAS_DE_ORIGEM]
        if invalidos:
            raise _recusa("APIGUIA03", f"IdSistemaOrigem inválido:{invalidos[0]}")

    def _dctf_guia(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        self._conferir_origens(dados)
        atual = self._mais_recente(contribuinte, dados)
        if atual is None:
            return _aviso("MG08", "Não foi encontrada Declaração com os dados informados.")
        if atual["situacao"] != "ATIVA":
            raise _recusa(
                "APIGUIA01",
                "Não é permitido emitir guia de pagamento de declarações não ativas.",
            )
        if atual["saldo"] <= 0:
            raise _recusa(
                "GUIA03", "Não há débitos com saldo a pagar para emissão da guia de pagamento."
            )
        return _executado("Emissor Guia Pagamento executado com sucesso."), {
            "PDFByteArrayBase64": PDF_SIMULADO
        }

    def _dctf_guia_andamento(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        self._conferir_origens(dados)
        atual = self._mais_recente(contribuinte, dados)
        if atual is None or atual["situacao"] != "EM_ANDAMENTO":
            return _aviso("MG08", "Não foi encontrada Declaração com os dados informados.")
        return [
            mensagem("[Sucesso-DCTFWEB]", "Requisição efetuada com sucesso."),
            mensagem(
                "[Aviso-DCTFWEB-MG11]",
                "Emissor Guia Pagamento de DCTF em Andamento executado com sucesso.",
            ),
        ], {"PDFByteArrayBase64": PDF_SIMULADO}

    # -- TRANSDECLARACAO310 ----------------------------------------------------------------------------------

    def _dctf_transmitir(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        bruto = dados.get("xmlAssinadoBase64")
        if not bruto:
            raise _recusa("TRANS21", "O campo XMLAssinadoBase64 é obrigatório")
        try:
            conteudo = base64.b64decode(str(bruto), validate=True)
        except ValueError:
            raise _recusa(
                "TRANS20", "O campo XMLAssinadoBase64 não contém um base 64 válido"
            ) from None
        atual = self._mais_recente(contribuinte, dados)
        if atual is None:
            raise _recusa("MG08", "Não foi encontrada Declaração com os dados informados.")
        if atual["situacao"] == "ATIVA":
            raise _recusa("TRANS11", "A declaração já foi transmitida.")
        if atual["xml_gerado"] is None:
            raise _recusa(
                "TRANS07",
                "Não foi encontrado XML Gerado para validar a autenticidade do XML Assinado.",
            )
        if _ASSINATURA.search(conteudo) is None:
            raise _recusa("TRANS17", "A tag Signature deve ser filha da tag ProcDctf.")
        if _ASSINATURA.sub(b"", conteudo) != atual["xml_gerado"].encode():
            raise _recusa("TRANS04", "XML com conteúdo inválido enviado para transmissão.")
        atual["situacao"] = "ATIVA"
        atual["recibo"] = self._proximo()
        atual["xml_assinado"] = str(bruto)
        return _executado("Transmissor Declaração Assinada executado com sucesso."), {
            "NumeroRecibo": atual["recibo"]
        }


__all__ = ["DctfwebSimulada", "EstadoDctfweb", "chave_da_declaracao"]
