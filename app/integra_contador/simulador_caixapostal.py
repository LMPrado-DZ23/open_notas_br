"""Caixa Postal e DTE do simulador, pelas páginas de entrada e saída e de mensagens do Integra-CaixaPostal.

O que as páginas **não** dizem e o simulador escolhe, declarado:

- o HTTP das mensagens `Erro-CAIXAPOSTAL-01/02/03` de "não encontrado" e `AcessoNegado-CAIXAPOSTAL-13`: 404 e 403;
  as `EntradaIncorreta-*`, 400;
- os campos `Number(n)` de saída (`indicadorMensagensNovas`, as quantidades, `codigo`): o exemplo os manda como
  texto com zeros à esquerda e o simulador repete o exemplo;
- a saída de `MSGCONTRIBUINTE61` segue a **tabela** (campos direto em `dados`); o exemplo os embrulha em `conteudo`.
  `MSGDETALHAMENTO62`, `ANEXOSMSG65`, `QTQMSG64` e `URLANEXOMSG66` embrulham em `conteudo` na tabela e no exemplo;
- `dados` com valor em serviço sem parâmetro: a página não tem mensagem para isso, e o simulador ignora;
- chave de anexo que o contribuinte não tem em nenhuma mensagem: `EntradaIncorreta-CAIXAPOSTAL-0D` (a mais
  próxima da página), e anexo de mensagem sem ciência: `-0E`, como diz a página;
- a URL pré-assinada é sintética e de domínio `.invalid`: nada nela abre arquivo algum.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from app.integra_contador.simulador_base import Mensagens, Recusa, Saida, mensagem

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.integra_contador.simulador_servicos import EstadoServicos

#: "Até 50 elementos por página" (`MSGCONTRIBUINTE61`).
TAMANHO_PAGINA: Final = 50
#: Campos da tabela "Objeto Mensagem" da lista (os outros do detalhe ficam de fora da lista).
CAMPOS_DA_LISTA: Final = (
    "codigoSistemaRemetente",
    "codigoModelo",
    "dataEnvio",
    "horaEnvio",
    "numeroControle",
    "indicadorLeitura",
    "indicadorFavorito",
    "dataLeitura",
    "horaLeitura",
    "dataExclusao",
    "horaExclusao",
    "dataCiencia",
    "assuntoModelo",
    "dataValidade",
    "origemModelo",
    "valorParametroAssunto",
    "relevancia",
    "isn",
    "tipoOrigem",
    "descricaoOrigem",
)
#: `dados_de_dominio` do DTE.
STATUS_DTE: Final = {
    -2: "NI inválido",
    -1: "NI Não optante",
    0: "NI Optante DTE",
    1: "NI Optante Simples",
    2: "NI Optante DTE e Simples",
}
SUCESSO: Final = "Sucesso-CAIXAPOSTAL-00"


@dataclass
class EstadoCaixaPostal:
    """Mensagens (campos da página) e o que a Receita já registrou, por contribuinte."""

    #: Da mais nova para a mais antiga; `isn` em texto de 10 posições.
    mensagens: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: `(contribuinte, isn)` com ciência registrada por `MSGDETALHAMENTO62`.
    ciencias: set[tuple[str, str]] = field(default_factory=set)
    #: `isn` → `{"anexosMensagem": [...], "anexosModelo": [...]}` (cada anexo, `chave` e `idVersao`).
    anexos: dict[str, dict[str, list[dict[str, str]]]] = field(default_factory=dict)
    #: CNPJ básico (8 posições) → `indicadorEnquadramento` do DTE; sem entrada é "não optante" (-1).
    dte: dict[str, int] = field(default_factory=dict)
    #: O detalhe responde 200 sem o `Sucesso-CAIXAPOSTAL-00` e o `codigo` "00" (a página não prevê isso; o teste
    #: exerce a trilha de uma resposta que não prova a ciência).
    detalhe_sem_prova: bool = False


def _recusa(codigo: str, texto: str, status: int = 400) -> Recusa:
    tipo = "EntradaIncorreta" if status == 400 else "Erro"
    return Recusa(status, f"{tipo}-CAIXAPOSTAL-{codigo}", texto)


def _ponteiro(posicao: int) -> str:
    return f"{posicao:024d}"


class CaixaPostalSimulada:
    """Mistura do `ServicosSimulados`: tratadores do Caixa Postal e do DTE."""

    contratante: str
    servicos: EstadoServicos
    _data_hora: Callable[[], str]

    def tratadores_caixa_postal(self) -> dict[str, Callable[[str, dict[str, Any]], Saida]]:
        return {
            "MSGCONTRIBUINTE61": self._cx_listar,
            "MSGDETALHAMENTO62": self._cx_detalhar,
            "INNOVAMSG63": self._cx_indicador,
            "QTQMSG64": self._cx_quantidade,
            "ANEXOSMSG65": self._cx_anexos,
            "URLANEXOMSG66": self._cx_url,
            "CONSULTASITUACAODTE111": self._dte,
        }

    @property
    def _cx(self) -> EstadoCaixaPostal:
        return self.servicos.caixa_postal

    @staticmethod
    def _sucesso() -> Mensagens:
        return [mensagem(SUCESSO, "Requisição efetuada com sucesso.")]

    def _do_contribuinte(self, contribuinte: str) -> list[dict[str, Any]]:
        return self._cx.mensagens.get(contribuinte, [])

    def _achar(self, contribuinte: str, isn: Any) -> dict[str, Any]:
        """A mensagem do contribuinte; do outro é `AcessoNegado-13`, e inexistente, `Erro-02`."""
        for dono, lista in self._cx.mensagens.items():
            for achada in lista:
                if achada["isn"] == isn:
                    if dono != contribuinte:
                        raise Recusa(
                            403,
                            "AcessoNegado-CAIXAPOSTAL-13",
                            "Usuário sem autorização para acessar a mensagem do contribuinte.",
                        )
                    return achada
        raise _recusa("02", "ISN não encontrado.", 404)

    # -- MSGCONTRIBUINTE61 ------------------------------------------------------------------------------------

    def _cx_listar(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        if dados.get("statusLeitura") not in (0, 1, 2):
            raise _recusa("08", "Status fora do domínio.")
        if dados.get("indicadorFavorito") not in (None, 0, 1):
            raise _recusa("07", "Indicador de filtro fora de domínio.")
        referencia = dados.get("cnpjReferencia")
        if referencia is not None and str(referencia)[:8] != contribuinte[:8]:
            raise _recusa(
                "10", "CNPJ básico do filtro deve ser ugual ao CNPJ básico do contribuinte."
            )
        status, favorito = dados["statusLeitura"], dados.get("indicadorFavorito")
        achadas = [
            m
            for m in self._do_contribuinte(contribuinte)
            if (status == 0 or m["indicadorLeitura"] == ("1" if status == 1 else "0"))
            and (favorito is None or m["indicadorFavorito"] == str(favorito))
        ]
        inicio = (
            int(str(dados.get("ponteiroPagina") or 0)) if dados.get("indicadorPagina") == 1 else 0
        )
        pagina = achadas[inicio : inicio + TAMANHO_PAGINA]
        if not pagina:
            raise _recusa("02", "Contribuinte não possui mensagem para filtro fornecido.", 404)
        proxima = inicio + TAMANHO_PAGINA
        return self._sucesso(), {
            "codigo": "00",
            "indicadorUltimaPagina": "S" if proxima >= len(achadas) else "N",
            "quantidadeMensagens": len(pagina),
            "ponteiroPaginaRetornada": _ponteiro(inicio),
            "ponteiroProximaPagina": _ponteiro(proxima),
            "cnpjMatriz": contribuinte,
            "listaMensagens": [{c: m.get(c, "") for c in CAMPOS_DA_LISTA} for m in pagina],
        }

    # -- MSGDETALHAMENTO62 ----------------------------------------------------------------------------------

    def _cx_detalhar(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        achada = self._achar(contribuinte, dados.get("isn"))
        if str(achada.get("dataValidade") or "99991231") < self._data_hora()[:8]:
            raise _recusa("03", "Mensagem expirada não pode ser lida.", 404)
        self._cx.ciencias.add((contribuinte, achada["isn"]))
        achada["indicadorLeitura"] = "1"
        achada["dataCiencia"] = achada.get("dataCiencia") or self._data_hora()[:8]
        detalhe = {**achada, "dataExpiracao": achada.get("dataValidade", "")}
        if self._cx.detalhe_sem_prova:
            return [], {"codigo": "99", "conteudo": [detalhe]}
        return self._sucesso(), {"codigo": "00", "conteudo": [detalhe]}

    # -- INNOVAMSG63 e QTQMSG64 -----------------------------------------------------------------------------

    def _cx_indicador(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        novas = sum(1 for m in self._do_contribuinte(contribuinte) if m["indicadorLeitura"] == "0")
        indicador = min(novas, 2)
        return self._sucesso(), {
            "codigo": "00",
            "conteudo": [{"indicadorMensagensNovas": str(indicador)}],
        }

    def _cx_quantidade(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        todas = self._do_contribuinte(contribuinte)

        def contar(condicao: Callable[[dict[str, Any]], bool]) -> str:
            return f"{sum(1 for m in todas if condicao(m)):09d}"

        nao_lidas = contar(lambda m: m["indicadorLeitura"] == "0")
        return self._sucesso(), {
            "codigo": "00",
            "conteudo": [
                {
                    "quantidadeMensagensLidas": contar(lambda m: m["indicadorLeitura"] == "1"),
                    "quantidadeMensagensNaoLidas": nao_lidas,
                    "quantidadeMensagensNovas": nao_lidas,
                    "quantidadeMensagensFavoritas": contar(lambda m: m["indicadorFavorito"] == "1"),
                    "quantidadeMensagensRelevantes": contar(lambda m: m["relevancia"] == "2"),
                }
            ],
        }

    # -- ANEXOSMSG65 e URLANEXOMSG66 ------------------------------------------------------------------------

    def _cx_anexos(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        isn = dados.get("isn")
        achada = next((m for m in self._do_contribuinte(contribuinte) if m["isn"] == isn), None)
        if achada is None:
            raise _recusa("0D", "ISN inválido ou mensagem não encontrada.")
        if (contribuinte, isn) not in self._cx.ciencias:
            raise _recusa("0E", _SEM_CIENCIA)
        anexos = self._cx.anexos.get(str(isn), {})
        return [mensagem("Sucesso-CAIXAPOSTAL-IN013", "Sucesso ao listar anexos.")], {
            "codigo": "IN013",
            "conteudo": [
                {
                    "anexosMensagem": anexos.get("anexosMensagem", []),
                    "anexosModelo": anexos.get("anexosModelo", []),
                }
            ],
        }

    def _cx_url(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        chave, versao = dados.get("chave"), dados.get("idVersao")
        if not chave or not versao or len(str(chave)) > 500 or len(str(versao)) > 64:
            raise _recusa(
                "0C",
                "O campo chave é obrigatório e deve possuir no máximo 500 caracteres. / O campo idVersao é "
                "obrigatório e deve possuir no máximo 64 caracteres.",
            )
        dono = next(
            (
                m["isn"]
                for m in self._do_contribuinte(contribuinte)
                for lista in self._cx.anexos.get(m["isn"], {}).values()
                if {"chave": chave, "idVersao": versao} in lista
            ),
            None,
        )
        if dono is None:
            raise _recusa("0D", "ISN inválido ou mensagem não encontrada.")
        if (contribuinte, dono) not in self._cx.ciencias:
            raise _recusa(
                "0E", _SEM_CIENCIA.replace("A listagem de anexos", "A obtenção de URL de anexo")
            )
        return [mensagem("Sucesso-CAIXAPOSTAL-200", "URL pré-assinada obtida com sucesso.")], {
            "codigo": "200",
            "conteudo": [
                {
                    "urlPreAssinada": f"https://anexos-simulados.invalid/{chave}"
                    f"?versionId={versao}&X-Amz-Expires=300"
                }
            ],
        }

    # -- DTE -------------------------------------------------------------------------------------------------

    def _dte(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        indicador = self._cx.dte.get(contribuinte[:8], -1)
        return [mensagem("Sucesso-DTE-01", "Requisição CNPJ efetuada com sucesso.")], {
            "indicadorEnquadramento": indicador,
            "statusEnquadramento": STATUS_DTE[indicador],
        }


_SEM_CIENCIA: Final = (
    "A listagem de anexos somente poderá ser retornada para mensagens que já tenham a ciência de leitura "
    "registrada, conforme disposto no art. 23, § 2º, inciso III, do Decreto nº 70.235/1972."
)

__all__ = ["CaixaPostalSimulada", "EstadoCaixaPostal"]
