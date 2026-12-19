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
from app.integra_contador.simulador_caixapostal import CaixaPostalSimulada, EstadoCaixaPostal
from app.integra_contador.simulador_dctfweb import DctfwebSimulada, EstadoDctfweb
from app.integra_contador.simulador_mit import EstadoMit, MitSimulado
from app.integra_contador.simulador_parcelamentos import EstadoParcelamentos, ParcelamentosSimulados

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
    #: DAS do MEI emitidos: número → (CNPJ, período).
    das_mei: dict[str, tuple[str, str]] = field(default_factory=dict)
    beneficios: dict[tuple[str, str], bool] = field(default_factory=dict)
    #: Períodos já pagos (`Aviso-PGMEI-MSG_23018`) e em dívida ativa, por CNPJ.
    pagos_mei: set[tuple[str, str]] = field(default_factory=set)
    divida_ativa: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    dasn: dict[tuple[str, int], list[dict[str, Any]]] = field(default_factory=dict)
    #: (CNPJ, ano) com estouro de até 20%: a regra do limite não é do simulador, o teste a declara.
    excessos: set[tuple[str, int]] = field(default_factory=set)
    #: (CNPJ, ano) cuja entrega a página recusa com `Aviso-DASNSIMEI-1000x` e HTTP 200, sem declaração.
    dasn_avisos: dict[tuple[str, int], tuple[str, str]] = field(default_factory=dict)
    #: Documentos de arrecadação pagos, por contribuinte (o que o PAGTOWEB lista).
    pagamentos: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: Receitas que o Sicalc conhece: código → descrição.
    receitas: dict[str, str] = field(default_factory=lambda: {"0190": "IRPF - CARNE-LEAO"})
    darfs: dict[str, str] = field(default_factory=dict)
    #: SITFIS: protocolo do dia por contribuinte e quantas emissões ainda respondem "em processamento".
    protocolos: dict[str, str] = field(default_factory=dict)
    sitfis_em_processamento: int = 0
    #: Em processamento depois do tempo de espera responde 204 (nova espera no `ETag`) em vez de 202.
    sitfis_204: bool = False
    caixa_postal: EstadoCaixaPostal = field(default_factory=EstadoCaixaPostal)
    dctfweb: EstadoDctfweb = field(default_factory=EstadoDctfweb)
    mit: EstadoMit = field(default_factory=EstadoMit)
    parcelamentos: EstadoParcelamentos = field(default_factory=EstadoParcelamentos)


class ServicosSimulados(CaixaPostalSimulada, DctfwebSimulada, MitSimulado, ParcelamentosSimulados):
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
            "GERARDASPDF21": self._das_mei,
            "GERARDASCODBARRA22": self._das_mei_codigo_barras,
            "ATUBENEFICIO23": self._beneficio_mei,
            "DIVIDAATIVA24": self._divida_ativa_mei,
            "EMITIRCCMEI121": self._emitir_ccmei,
            "DADOSCCMEI122": self._dados_ccmei,
            "CCMEISITCADASTRAL123": self._situacao_ccmei,
            "TRANSDECLARACAO151": self._dasn_transmitir,
            "CONSULTIMADECREC152": self._dasn_consultar,
            "GERARDASEXCESSO153": self._dasn_excesso,
            "PAGAMENTOS71": self._pagamentos,
            "CONTACONSDOCARRPG73": self._contar_pagamentos,
            "COMPARRECADACAO72": self._comprovante,
            "CONSULTAAPOIORECEITAS52": self._receita_sicalc,
            "CONSOLIDARGERARDARF51": self._darf,
            "GERARDARFCODBARRA53": self._darf_codigo_barras,
            **self.tratadores_caixa_postal(),
            **self.tratadores_dctfweb(),
            **self.tratadores_mit(),
            **self.tratadores_parcelamentos(),
        }

    # -- respostas com cabeçalho (304, 202, 204) -------------------------------------------------------------

    def resposta_especial(
        self, servico: catalogo.Servico, contribuinte: str, autor: str, dados: dict[str, Any]
    ) -> tuple[int, Mensagens, Any, dict[str, str]] | None:
        if servico is catalogo.ENVIAR_TERMO_PROCURADOR:
            return self.enviar_termo(autor, dados)
        if servico is catalogo.SOLICITAR_PROTOCOLO_SITFIS:
            return self._protocolo_sitfis(contribuinte)
        if servico is catalogo.EMITIR_RELATORIO_SITFIS:
            return self._relatorio_sitfis(contribuinte, dados)
        return None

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

    # -- PGMEI -----------------------------------------------------------------------------------------------

    def _detalhe_das_mei(self, contribuinte: str, periodo: str) -> dict[str, Any]:
        numero = f"07{self._proximo():015d}"
        self.servicos.das_mei[numero] = (contribuinte, periodo)
        return {
            "periodoApuracao": periodo,
            "numeroDocumento": numero,
            "dataVencimento": None,
            "dataLimiteAcolhimento": None,
            "valores": {"principal": 70.6, "multa": 0.0, "juros": 0.0, "total": 70.6},
            "observacao1": "DAS SIMULADO",
            "observacao2": "",
            "observacao3": "",
            "composicao": [],
        }

    def _pedido_das_mei(self, contribuinte: str, dados: dict[str, Any]) -> str | Saida:
        periodo = str(dados.get("periodoApuracao") or "")
        if len(periodo) != 6 or not (periodo.isascii() and periodo.isdigit()):
            raise _recusa("PGMEI", "MSG_23030", "Parâmetro de entrada inválido.")
        if (contribuinte, periodo) in self.servicos.pagos_mei:
            return [
                mensagem(
                    "[Aviso-PGMEI-MSG_23018]",
                    "Já foi efetuado pagamento para este PA. Não será gerado DAS.",
                )
            ], None
        return periodo

    def _das_mei(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        periodo = self._pedido_das_mei(contribuinte, dados)
        if not isinstance(periodo, str):
            return periodo
        detalhe = self._detalhe_das_mei(contribuinte, periodo)
        return [mensagem("Sucesso-PGMEI", "Requisição efetuada com sucesso.")], [
            {"pdf": PDF_SIMULADO, "cnpjCompleto": contribuinte, "detalhamento": detalhe}
        ]

    def _das_mei_codigo_barras(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        periodo = self._pedido_das_mei(contribuinte, dados)
        if not isinstance(periodo, str):
            return periodo
        detalhe = self._detalhe_das_mei(contribuinte, periodo)
        detalhe["codigoDeBarras"] = ["85800000000", "70600000000", "00000000000", "00000000000"]
        return [mensagem("Sucesso-PGMEI", "Requisição efetuada com sucesso.")], [
            {"cnpjCompleto": contribuinte, "detalhamento": detalhe}
        ]

    def _beneficio_mei(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        info = dados.get("infoBeneficio") or []
        if not dados.get("anoCalendario") or not info:
            raise _recusa("PGMEI", "MSG_23030", "Parâmetro de entrada inválido.")
        saida = []
        for item in info:
            periodo = str(item["periodoApuracao"])
            self.servicos.beneficios[(contribuinte, periodo)] = bool(item["indicadorBeneficio"])
            saida.append(
                {
                    "paOriginal": periodo,
                    "indicadorBeneficio": bool(item["indicadorBeneficio"]),
                    "paAgrupado": periodo,
                }
            )
        return [mensagem("Sucesso-PGMEI", "Requisição efetuada com sucesso.")], saida

    def _divida_ativa_mei(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ano = str(dados.get("anoCalendario"))
        debitos = [
            d
            for d in self.servicos.divida_ativa.get(contribuinte, [])
            if str(d["periodoApuracao"]).startswith(ano)
        ]
        if not debitos:
            return [mensagem("[Aviso-PGMEI-25001]", "Não há débitos em dívida ativa.")], None
        return [mensagem("Sucesso-PGMEI", "Requisição efetuada com sucesso.")], debitos

    # -- CCMEI -----------------------------------------------------------------------------------------------

    def _emitir_ccmei(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        return [mensagem("[SUCESSO-CCMEI-SUC-00030]", "Requisição efetuada com sucesso.")], {
            "cnpj": contribuinte,
            "pdf": PDF_SIMULADO,
        }

    def _dados_ccmei(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        return [mensagem("[SUCESSO-CCMEI-SUC-00020]", "Requisição efetuada com sucesso.")], {
            "cnpj": contribuinte,
            "nomeEmpresarial": "EMPRESA SIMULADA",
            "situacaoCadastralVigente": "ATIVA",
            "enquadramento": {"situacao": "Enquadrado", "optanteMei": True, "PeriodosMei": []},
        }

    def _situacao_ccmei(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        if len(contribuinte) != 11:
            raise _recusa(
                "CCMEI",
                "CRT-5010",
                "Informado tipo 2(CNPJ) para a consulta CCMEISITCADASTRAL123. O correto é tipo 1(CPF).",
            )
        return [
            mensagem("[Aviso-CCMEI-BSN-0100]", "O CPF pesquisado não possui nenhuma empresa MEI")
        ], None

    # -- DASN-SIMEI ------------------------------------------------------------------------------------------

    @staticmethod
    def _cnpj_e_ano(contribuinte: str, dados: dict[str, Any]) -> int:
        if dados.get("cnpjCompleto") != contribuinte or not isinstance(
            dados.get("anoCalendario"), int
        ):
            raise Recusa(400, "EntradaIncorreta-DASNSIMEI-10000", "Dados de entrada inválidos.")
        return int(dados["anoCalendario"])

    def _dasn_transmitir(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ano = self._cnpj_e_ano(contribuinte, dados)
        if not isinstance(dados.get("declaracao"), dict):
            raise Recusa(400, "EntradaIncorreta-DASNSIMEI-10000", "Dados de entrada inválidos.")
        aviso = self.servicos.dasn_avisos.get((contribuinte, ano))
        if aviso is not None:
            return [mensagem(*aviso)], None
        anteriores = self.servicos.dasn.setdefault((contribuinte, ano), [])
        declaracao = {
            "cnpjCompleto": contribuinte,
            "anoCalendario": ano,
            "nomeEmpresarial": "EMPRESA SIMULADA",
            "idDeclaracao": f"{contribuinte[:8]}{ano}{len(anteriores) + 1:03d}",
            "dataTransmissao": self._data_hora(),
            "codigoTipoDeclaracao": 2 if anteriores else 1,
            "reciboEntrega": {
                "numeroRecibo": f"{self._proximo():017d}",
                "recibo": {"nomeArquivo": "DASNSIMEI-Recibo-SIMULADO.pdf", "pdf": PDF_SIMULADO},
            },
        }
        anteriores.append(declaracao)
        return [
            mensagem("[Aviso-DASNSIMEI-00000]", "Declaração transmitida com sucesso.")
        ], declaracao

    def _dasn_consultar(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ano = self._cnpj_e_ano(contribuinte, dados)
        return [mensagem("[Sucesso-DASNSIMEI]", "Requisição efetuada com sucesso.")], list(
            self.servicos.dasn.get((contribuinte, ano), [])
        )

    def _dasn_excesso(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        ano = self._cnpj_e_ano(contribuinte, dados)
        if (contribuinte, ano) not in self.servicos.excessos:
            return [
                mensagem(
                    "Aviso-DASNSIMEI-33101",
                    "Declaração não possui estouro de receita bruta anual em até 20% para emissão de DAS "
                    "de excesso de receita.",
                )
            ], None
        return [mensagem("[Sucesso-DASNSIMEI]", "Requisição efetuada com sucesso.")], {
            "periodoApuracao": f"{ano}12",
            "numeroDocumento": f"07{self._proximo():015d}",
            "valores": {
                "valorPrincipal": 10.0,
                "valorMulta": 0.0,
                "valorJuros": 0.0,
                "valorTotal": 10.0,
            },
            "documento": {"nomeArquivo": "DAS-EXCESSO-SIMULADO.pdf", "pdf": PDF_SIMULADO},
        }

    # -- PAGTOWEB --------------------------------------------------------------------------------------------

    def _filtrar_pagamentos(self, contribuinte: str, dados: dict[str, Any]) -> list[dict[str, Any]]:
        numeros = set(dados.get("numeroDocumentoLista") or [])
        receitas = set(dados.get("codigoReceitaLista") or [])
        return [
            p
            for p in self.servicos.pagamentos.get(contribuinte, [])
            if (not numeros or p["numeroDocumento"] in numeros)
            and (not receitas or p["receitaPrincipal"]["codigo"] in receitas)
        ]

    def _pagamentos(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        tamanho, primeiro = dados.get("tamanhoDaPagina"), dados.get("primeiroDaPagina")
        if not isinstance(tamanho, int) or not 1 <= tamanho <= 100 or not isinstance(primeiro, int):
            raise Recusa(
                400,
                "EntradaIncorreta-PAGTOWEB-00001",
                "Parâmetro de entrada tamanhoDaPagina inválido",
            )
        achados = self._filtrar_pagamentos(contribuinte, dados)
        return [mensagem("Sucesso-PAGTOWEB-00000", "Requisição efetuada com sucesso.")], achados[
            primeiro : primeiro + tamanho
        ]

    def _contar_pagamentos(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        return [mensagem("Sucesso-PAGTOWEB-00000", "Requisição efetuada com sucesso.")], len(
            self._filtrar_pagamentos(contribuinte, dados)
        )

    def _comprovante(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        numero = dados.get("numeroDocumento")
        if not self._filtrar_pagamentos(contribuinte, {"numeroDocumentoLista": [numero]}):
            raise Recusa(
                400, "EntradaIncorreta-PAGTOWEB-00002", "Usuário não pode consultar o documento"
            )
        return [
            mensagem("Sucesso-PAGTOWEB-00000", "Requisição efetuada com sucesso.")
        ], PDF_SIMULADO

    # -- Sicalc ----------------------------------------------------------------------------------------------

    def _receita_sicalc(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        codigo = str(dados.get("codigoReceita"))
        if codigo not in self.servicos.receitas:
            raise Recusa(404, "[EntradaIncorreta-SICALC]", "Código de receita não foi encontrado.")
        return [mensagem("[Sucesso-SICALC]", "Requisição efetuada com sucesso.")], {
            "codigoReceita": codigo,
            "descricaoReceita": self.servicos.receitas[codigo],
            "extensoes": [],
        }

    def _consolidar(self, dados: dict[str, Any]) -> dict[str, Any]:
        if str(dados.get("codigoReceita")) not in self.servicos.receitas:
            raise Recusa(400, "[EntradaIncorreta-SICALC]", "Código de receita não foi encontrado.")
        valor = Decimal(str(dados.get("valorImposto") or 0))
        if valor < 10:
            raise Recusa(
                400, "[EntradaIncorreta-SICALC]", "O valor total não pode ser inferior a R$10,00."
            )
        numero = f"{self._proximo():016d}"
        self.servicos.darfs[numero] = str(dados.get("codigoReceita"))
        return {
            "consolidado": {
                "valorPrincipalMoedaCorrente": float(valor),
                "valorTotalConsolidado": float(valor),
                "valorMultaMora": 0.0,
                "valorJuros": 0.0,
            },
            "numeroDocumento": numero,
        }

    def _darf(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        saida = self._consolidar(dados)
        saida["darf"] = PDF_SIMULADO
        return [mensagem("[Sucesso-SICALC]", "Requisição efetuada com sucesso.")], saida

    def _darf_codigo_barras(self, contribuinte: str, dados: dict[str, Any]) -> Saida:
        saida = self._consolidar(dados)
        saida["codigoDeBarras"] = ["85890000010", "00000000000", "00000000000", "00000000000"]
        return [mensagem("[Sucesso-SICALC]", "Requisição efetuada com sucesso.")], saida

    # -- SITFIS ----------------------------------------------------------------------------------------------

    def _protocolo_sitfis(self, contribuinte: str) -> tuple[int, Mensagens, Any, dict[str, str]]:
        if contribuinte in self.servicos.protocolos:
            return (
                304,
                [],
                None,
                {
                    "cache-control": "integra_sitfis_solicitar_relatorio",
                    "etag": f'"protocoloRelatorio:{self.servicos.protocolos[contribuinte]}"',
                    "expires": EXPIRES_TERMO,
                },
            )
        protocolo = f"PROTOCOLO-SIMULADO-{self._proximo():06d}"
        self.servicos.protocolos[contribuinte] = protocolo
        return (
            200,
            [
                mensagem("[Sucesso-Sitfis-SC01]", "A requisição foi efetuada com sucesso."),
                mensagem("[Aviso-Sitfis-AV01]", "Obtenha o relatório no serviço /emitir."),
            ],
            {"protocoloRelatorio": protocolo, "tempoEspera": 1000},
            {},
        )

    def _relatorio_sitfis(
        self, contribuinte: str, dados: dict[str, Any]
    ) -> tuple[int, Mensagens, Any, dict[str, str]]:
        if self.servicos.protocolos.get(contribuinte) != dados.get("protocoloRelatorio"):
            raise Recusa(400, "[EntradaIncorreta-Sitfis-EI01]", "Requisição inválida.")
        if self.servicos.sitfis_em_processamento:
            self.servicos.sitfis_em_processamento -= 1
            if self.servicos.sitfis_204:
                return 204, [], None, {"etag": '"tempoEspera:4000"'}
            return (
                202,
                [
                    mensagem(
                        "[Sucesso-Sitfis-SC02]",
                        "A emissão relatório de situação fiscal está em processamento.",
                    )
                ],
                {"tempoEspera": 4000},
                {},
            )
        del self.servicos.protocolos[contribuinte]
        return (
            200,
            [mensagem("[Sucesso-Sitfis-SC01]", "A requisição foi efetuada com sucesso.")],
            {"pdf": PDF_SIMULADO},
            {},
        )


__all__ = ["EXPIRACAO_TERMO", "SISTEMAS_ECAC", "EstadoServicos", "ServicosSimulados"]
