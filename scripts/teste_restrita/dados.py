"""As respostas da pessoa e o pedido de NFS-e que sai delas, no mesmo contrato do `/v2/nfse-nacional`.

Ambiente fixo: o pedido, a configuração e o XML saem de `AMBIENTE`, que nenhuma pergunta, argumento ou variável troca.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from typing import Any

from app.cadastro.municipios import por_ibge, ufs
from app.contrato_v2.nfse import ConteudoNfseV2In
from app.danfse import localidades
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.constants import VersaoLeiaute
from app.rtc import tabelas
from app.tax import classificacoes, indicadores_operacao, nbs
from app.tax.indicadores_operacao import IndicadorOperacao

from notasbr.cadastros import cnpj_valido, cpf_valido
from scripts.teste_restrita.conversa import Parada, dizer, escolher, perguntar, sim_ou_nao

AMBIENTE = AmbienteFiscal.HOMOLOGACAO
LEIAUTE = VersaoLeiaute.V1_02
VALOR_MAXIMO = Decimal("1000")
DESCRICAO = "TESTE EM PRODUCAO RESTRITA - SEM VALOR FISCAL"
DESCRICAO_SUBSTITUTA = f"{DESCRICAO} - DESCRICAO CORRIGIDA"
REGIMES = {
    "3": "Simples Nacional (microempresa ou empresa de pequeno porte)",
    "2": "MEI",
    "1": "Não optante (Lucro Presumido ou Lucro Real)",
}


@dataclass(frozen=True, slots=True)
class Tomador:
    documento: str
    nome: str
    municipio: str
    cep: str
    logradouro: str
    numero: str
    bairro: str


@dataclass(frozen=True, slots=True)
class Respostas:
    municipio: str
    regime: str
    inscricao_municipal: str
    c_trib_nac: str
    c_nbs: str
    c_ind_op: str
    c_class_trib: str
    valor: str
    tomador: Tomador | None

    @property
    def cidade(self) -> str:
        nome, uf = localidades.municipio(self.municipio) or (self.municipio, "")
        return f"{nome}/{uf}"

    def gravar(self, arquivo: Path) -> None:
        arquivo.write_text(
            json.dumps(self.como_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def como_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def de_dict(cls, dados: dict[str, Any]) -> Respostas:
        tomador = dados["tomador"]
        return cls(**{**dados, "tomador": Tomador(**tomador) if tomador else None})

    @classmethod
    def ler(cls, arquivo: Path) -> Respostas | None:
        """`None` quando não há respostas guardadas ou elas são de outra versão do roteiro."""
        try:
            return cls.de_dict(json.loads(arquivo.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, KeyError):
            return None


# ------------------------------------------------------------------------------------------- perguntas


def coletar(hoje: date) -> Respostas:
    municipio = _cidade("Cidade da empresa (ex.: Campinas/SP)")
    opcoes = list(REGIMES)
    regime = opcoes[escolher("Regime da empresa hoje:", list(REGIMES.values()))]
    if regime == "3" and not sim_ou_nao("O ISS da empresa é pago dentro do DAS?", padrao="S"):
        raise Parada(
            "este roteiro cobre o Simples com o ISS dentro do DAS; o ISS fora do DAS exige a alíquota do município",
            codigo="E0625",
        )
    inscricao = perguntar(
        "Inscrição municipal, só se a prefeitura a cadastrou no sistema nacional (Enter se não souber)",
        _inscricao,
    )
    c_trib_nac = perguntar(
        "Código de tributação nacional do serviço, 6 dígitos (ex.: 01.07.01)", _servico
    )
    c_nbs = _nbs()
    indicador = _indicador(hoje)
    c_class_trib = perguntar(
        "Classificação do IBS/CBS (000001 = tributação integral)",
        lambda texto: _classificacao(texto, hoje),
        padrao="000001",
    )
    valor = perguntar("Valor da nota de teste, em reais", _valor, padrao="10,00")
    obrigatorio = exige_tomador(indicador)
    if obrigatorio:
        dizer(
            "Com essa operação o imposto é do endereço do cliente: a nota exige cliente com CPF ou CNPJ e endereço."
        )
    dizer(
        "Cliente (tomador): não há fonte oficial de CPF ou CNPJ fictício aceito no teste, e o sistema confere o "
        "cadastro. Use dados verdadeiros de quem concorda, como o seu próprio CPF."
    )
    tomador = _tomador() if obrigatorio or sim_ou_nao("Informar cliente?", padrao="N") else None
    return Respostas(
        municipio,
        regime,
        inscricao,
        c_trib_nac,
        c_nbs,
        indicador.codigo,
        c_class_trib,
        valor,
        tomador,
    )


def exige_tomador(indicador: IndicadorOperacao) -> bool:
    """E0239 e E0243 do Anexo I v1.02: o local do fornecimento é o endereço do tomador ou do destinatário."""
    return indicador.local_incidencia.startswith("Endereço do")


def _sem_acento(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.strip().upper())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


@cache
def _codigos_ibge() -> dict[tuple[str, str], str]:
    itens = json.loads(localidades.ARQUIVO.read_text(encoding="utf-8"))
    return {(_sem_acento(item["nome"]), item["uf"]): item["codigo_ibge"] for item in itens}


def _cidade(texto: str) -> str:
    def ler(resposta: str) -> str:
        nome, _, uf = resposta.rpartition("/")
        if uf.strip().upper() not in ufs():
            raise ValueError("escreva cidade/UF, como Campinas/SP")
        codigo = _codigos_ibge().get((_sem_acento(nome), uf.strip().upper()))
        if codigo is None:
            raise ValueError("não achei essa cidade na tabela do IBGE")
        return codigo

    return perguntar(texto, ler)


def _inscricao(texto: str) -> str:
    if len(texto) > 15:
        raise ValueError("a inscrição municipal tem até 15 caracteres")
    return texto


def _so_digitos(texto: str, tamanho: int) -> str:
    digitos = "".join(c for c in texto if c.isascii() and c.isdigit())
    if len(digitos) != tamanho:
        raise ValueError(f"são {tamanho} dígitos")
    return digitos


def _servico(texto: str) -> str:
    codigo = _so_digitos(texto, 6)
    if codigo.startswith("99"):
        raise ValueError("o grupo 99 não é serviço com ISS, e este roteiro não o cobre")
    return codigo


def _nbs() -> str:
    def ler(resposta: str) -> str:
        if nbs.valido_para_dps(resposta):
            return nbs.normalizar(resposta)
        achados = [item for item in nbs.buscar_texto(resposta) if nbs.valido_para_dps(item.codigo)]
        for item in achados[:10]:
            dizer(f"    {item.codigo}  {item.descricao}")
        raise ValueError(
            "copie um dos códigos acima ou procure outra palavra" if achados else "NBS desconhecida"
        )

    codigo = perguntar(
        "Código NBS do serviço, 9 dígitos, ou uma palavra para procurar (ex.: consultoria)", ler
    )
    dizer(f"  {nbs.descricao(codigo)}")
    return codigo


def _indicador(hoje: date) -> IndicadorOperacao:
    """Os `cIndOp` vigentes que uma prestação comum usa: sem imóvel, sem operação gratuita e com local definido."""
    opcoes = [
        indicador
        for indicador in indicadores_operacao.vigentes_em(hoje)
        if not indicador.codigo.startswith("02")
        and indicador.local_incidencia != "NÃO DEFINIDO"
        and "não onerosas" not in indicador.tipo_operacao
    ]
    numero = escolher(
        "Tipo da operação para o IBS e a CBS (na dúvida, pergunte ao contador):",
        [f"{i.codigo} {i.tipo_operacao}: {i.local_incidencia}" for i in opcoes],
    )
    return opcoes[numero]


def _classificacao(texto: str, hoje: date) -> str:
    codigo = _so_digitos(texto, 6)
    classe = tabelas.classificacao(codigo, hoje)
    situacao = tabelas.cst(codigo[:3], hoje)
    if classe is None or situacao is None:
        raise ValueError("essa classificação não existe ou não vale hoje")
    if not situacao.exige_gibscbs or classe.trib_regular or situacao.diferimento:
        raise ValueError("este roteiro cobre só a classificação com IBS e CBS calculados na nota")
    item = classificacoes.buscar(codigo, quando=hoje)
    dizer(f"  {item.descricao if item else codigo}")
    return codigo


def _valor(texto: str) -> str:
    try:
        valor = Decimal(texto.replace(".", "").replace(",", ".") if "," in texto else texto)
    except InvalidOperation:
        raise ValueError("escreva o valor como 10,00") from None
    if not valor.is_finite() or not 0 < valor <= VALOR_MAXIMO or valor != round(valor, 2):
        raise ValueError(f"use um valor de teste até R$ {VALOR_MAXIMO}, com centavos")
    return f"{valor:.2f}"


def _documento(texto: str) -> str:
    documento = "".join(c for c in texto.upper() if c.isascii() and c.isalnum())
    if not (cpf_valido(documento) if len(documento) == 11 else cnpj_valido(documento)):
        raise ValueError("CPF ou CNPJ inválido")
    return documento


def _texto(maximo: int) -> Callable[[str], str]:
    def ler(resposta: str) -> str:
        if not 1 <= len(resposta) <= maximo:
            raise ValueError(f"escreva de 1 a {maximo} caracteres")
        return resposta

    return ler


def _tomador() -> Tomador:
    return Tomador(
        documento=perguntar("CPF ou CNPJ do cliente", _documento),
        nome=perguntar("Nome do cliente", _texto(300)),
        municipio=_cidade("Cidade do cliente (ex.: Campinas/SP)"),
        cep=perguntar("CEP", lambda texto: _so_digitos(texto, 8)),
        logradouro=perguntar("Rua ou avenida", _texto(255)),
        numero=perguntar("Número", _texto(60)),
        bairro=perguntar("Bairro", _texto(60)),
    )


# ------------------------------------------------------------------------------------------- pedido


def configuracao(respostas: Respostas, *, serie: str) -> TenantFiscalConfig:
    """A configuração fiscal do motor, em memória, com a adesão da cidade lida da planilha oficial."""
    municipio = por_ibge(respostas.municipio)
    if municipio is not None and municipio.status_convenio != "Conveniado Ativo":
        raise Parada(
            f"{respostas.cidade} não tem convênio ativo com o sistema nacional na planilha oficial de 24/11/2026",
            codigo="E0038",
        )
    return TenantFiscalConfig(
        municipio_ibge=respostas.municipio,
        ambiente=AMBIENTE,
        aderente_emissor_nacional=municipio is not None and municipio.emissor_nacional,
        aderente_confirmado_em=datetime.now(UTC) if municipio is not None else None,
        simples_nacional=respostas.regime != "1",
        optante_mei=respostas.regime == "2",
        regime_tributario={"1": 3, "2": 4, "3": 1}[respostas.regime],
        serie_dps=serie,
        inscricao_municipal=respostas.inscricao_municipal or None,
        codigo_tributacao_nacional=respostas.c_trib_nac,
    )


def conteudo(
    respostas: Respostas, *, cnpj: str, competencia: date, descricao: str = DESCRICAO
) -> ConteudoNfseV2In:
    """O pedido. Sem total de tributos aproximados: o gerador escolhe o grupo que o regime admite."""
    tomador = respostas.tomador
    return ConteudoNfseV2In.model_validate(
        {
            "calculo": {"id": "teste", "motor": "roteiro", "arredondamento": "nao-se-aplica"},
            "emitente": {
                "CNPJ": cnpj,
                "IM": respostas.inscricao_municipal or None,
                "regTrib": {
                    "opSimpNac": respostas.regime,
                    "regApTribSN": "1" if respostas.regime == "3" else None,
                    "regEspTrib": "0",
                },
            },
            "documento": {
                "cLocEmi": respostas.municipio,
                "dCompet": competencia,
                "toma": tomador
                and {
                    ("CPF" if len(tomador.documento) == 11 else "CNPJ"): tomador.documento,
                    "xNome": tomador.nome,
                    "end": {
                        "endNac": {"cMun": tomador.municipio, "CEP": tomador.cep},
                        "xLgr": tomador.logradouro,
                        "nro": tomador.numero,
                        "xBairro": tomador.bairro,
                    },
                },
                "serv": {
                    "locPrest": {"cLocPrestacao": respostas.municipio},
                    "cServ": {
                        "cTribNac": respostas.c_trib_nac,
                        "cNBS": respostas.c_nbs,
                        "xDescServ": descricao,
                    },
                },
                "valores": {
                    "vServPrest": {"vServ_cents": int(Decimal(respostas.valor) * 100)},
                    "trib": {"tribMun": {"tribISSQN": "1", "tpRetISSQN": "1"}},
                },
                "IBSCBS": {
                    "indFinal": "1",
                    "cIndOp": respostas.c_ind_op,
                    "valores": {
                        "trib": {
                            "CST": respostas.c_class_trib[:3],
                            "cClassTrib": respostas.c_class_trib,
                        }
                    },
                },
            },
        }
    )
