"""Matriz de capacidades com três dimensões independentes (B1).

Por que existe: a página antiga (`docs/ESTADO.md`) misturava três coisas num único rótulo `BLOCKED`. Isso
escondia a diferença entre "falta credencial" (dependência externa) e "falta código" (trabalho nosso) — e
fazia NFC-e parecer bloqueada pelo CSC quando, na verdade, não havia gerador de modelo 65.

Cada célula tem:

1. **Implementação** — o código existe?
2. **Validação** — até onde foi provado?  (o nível de validação *implica* o ambiente: `TESTED_LOCAL` é
   mock/local, `TESTED_INTEGRATION` é transporte falso com respostas reais de leiaute, `HOMOLOGATED` exige
   protocolo real em homologação/produção restrita, `PRODUCTION_VALIDATED` exige produção autorizada.)
3. **Dependência** — o que impede o próximo nível.

Regras que o gerador faz valer (`validar()`):

- `HOMOLOGATED`/`PRODUCTION_VALIDATED` exigem `evidencia` que exista no repositório.
- `NOT_APPLICABLE` exige `fonte` citando onde o autorizador dispensa a capacidade.
- `FONTE_OFICIAL_INDISPONIVEL` exige `pesquisa` registrada.
- Teste citado em `evidencia` tem de existir — caminho apagado quebra a geração, não passa silencioso.

O arquivo gerado é `docs/MATRIZ-CAPACIDADES.md`; nunca editar à mão.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
_UFS_IBGE = frozenset(
    item["sigla"]
    for item in json.loads((RAIZ / "data" / "ibge_ufs.json").read_text(encoding="utf-8"))
)
_CODIGOS_MUNICIPIOS_IBGE = frozenset(
    item["codigo_ibge"]
    for item in json.loads((RAIZ / "data" / "ibge_municipios.json").read_text(encoding="utf-8"))
)


class Implementacao(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    IMPLEMENTATION_PENDING = "IMPLEMENTATION_PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    IMPLEMENTED = "IMPLEMENTED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class Validacao(StrEnum):
    NONE = "NONE"
    TESTED_LOCAL = "TESTED_LOCAL"
    TESTED_INTEGRATION = "TESTED_INTEGRATION"
    HOMOLOGATED = "HOMOLOGATED"
    PRODUCTION_VALIDATED = "PRODUCTION_VALIDATED"


class MapeamentoEscopo(StrEnum):
    PENDENTE = "PENDENTE"
    COMPLETO = "COMPLETO"


class Dependencia(StrEnum):
    NONE = "NONE"
    # 2026-12-04: o proprietario informou que os certificados A1 (PF e PJ) estao na maquina, mas **nao autorizou
    CERTIFICADO_A1 = "CERTIFICADO_A1"
    CREDENCIAMENTO = "CREDENCIAMENTO"
    CSC = "CSC"
    CSRT = "CSRT"
    CONTRATO_MUNICIPAL = "CONTRATO_MUNICIPAL"
    CREDENCIAL_MUNICIPAL = "CREDENCIAL_MUNICIPAL"
    CONTRATO_EXTERNO = "CONTRATO_EXTERNO"
    #: Contrato do Integra Contador na Loja Serpro, consumer key/secret e e-CNPJ do contratante (atos do dono).
    CONTRATO_SERPRO = "CONTRATO_SERPRO"
    FONTE_OFICIAL_INDISPONIVEL = "FONTE_OFICIAL_INDISPONIVEL"
    AUTORIZACAO_DO_DONO = "AUTORIZACAO_DO_DONO"
    OUTRA_DEPENDENCIA = "OUTRA_DEPENDENCIA"


DOCUMENTOS: tuple[str, ...] = (
    "NFS-e nacional",
    "NFS-e municipal (ABRASF)",
    "NF-e (55)",
    "NFC-e (65)",
    "CT-e (57)",
    "CT-e OS (67)",
    "MDF-e (58)",
    "BP-e (63)",
    "BP-e TM (63)",
    "BP-e TA (63)",
    "NFCom (62)",
    "NFAg (75)",
    "NFGás (76)",
    "NF3e (66)",
    "DC-e (99)",
)

CAPACIDADES: tuple[str, ...] = (
    "geração",
    "validação XSD",
    "assinatura",
    "transmissão",
    "autorização síncrona",
    "autorização assíncrona",
    "consulta de recibo",
    "consulta por chave/situação",
    "cancelamento",
    "carta de correção",
    "inutilização",
    "manifestação do destinatário",
    "distribuição DF-e",
    "contingência",
    "representação (PDF)",
    "armazenamento",
    "numeração",
)

#: Eventos próprios de um documento, fora da grade comum a todos (uma linha só onde a fonte os define).
CAPACIDADES_EVENTOS: tuple[str, ...] = (
    "vinculação de pagamento",
    "substituição e ajuste",
    "evento de tributação do Simples Nacional",
    "conciliação financeira",
    "cancelamento da conciliação financeira",
    "insucesso na entrega",
    "cancelamento do insucesso na entrega",
    "ator interessado (transportador)",
    "comprovante de entrega da NF-e",
    "cancelamento do comprovante de entrega da NF-e",
    "prorrogação do ICMS na remessa para industrialização",
    "cancelamento da prorrogação do ICMS na remessa para industrialização",
)

#: Grupos do leiaute com recusa própria: uma linha por grupo.
CAPACIDADES_GRUPOS: tuple[str, ...] = (
    "grupo entrega",
    "grupo autXML",
    "grupo compra",
    "grupo DFeReferenciado",
)

CAPACIDADES_UNIVERSAIS: tuple[str, ...] = (
    "emissão municipal por padrão",
    "consulta municipal por padrão",
    "cancelamento municipal por padrão",
    "NF-e recebida via DistDFe e manifestação",
    "CT-e recebido via distribuição",
    "MDF-e recebido/distribuído",
    "NFS-e tomada via ADN",
    "NSU contínuo e cooldown persistido",
    "webhook de documento recebido",
    "consulta estruturada, XML e PDF",
    "cálculo tributário",
    "hierarquia consumidor → tenant → empresa → estabelecimento",
    "credenciais e escopos por consumidor",
    "webhooks, cotas e rate limit por consumidor",
    "auditoria e relatório de uso por consumidor",
    "vínculo autorizado sem duplicar certificado, cofre ou numeração",
    "migração expand-contract compatível com /v1",
    "isolamento cruzado em DB",
    "isolamento cruzado em API",
    "isolamento cruzado em cache",
    "isolamento cruzado em storage",
    "isolamento cruzado em filas",
    "isolamento cruzado em DLQ",
    "isolamento cruzado em logs",
    "isolamento cruzado sob concorrência",
    "recebimento completo (V7 §10.1)",
    "venda/pedido → documento e gatilho idempotente (V7 §10.2)",
    "preflight e onboarding por UF/município (V7 §10.3)",
    "Capability API por documento, UF e ambiente (V7 §10.4)",
    "catálogo de rejeições em português (V7 §10.5)",
    "prévia de cálculo com memória, versão e fonte (V7 §10.6)",
    "llms.txt, documentação e MCP escopado (V7 §10.7)",
    "detector de Nota Técnica para backlog sem ativação (V7 §10.8)",
    "exportação XML em lote e permissões delegadas (V7 §10.9)",
    "infRespTec e CSRT por UF em cofre (V7 §10.10)",
)

DOMINIOS_UNIVERSAIS: tuple[str, ...] = (
    "NFS-e municipal por padrão",
    "Recebidas e tomadas",
    "Motor tributário universal",
    "Multiconsumidor",
    "Capacidades de backend (V7 §10)",
    "Integra Contador",
    "Operação e escala (V7 E15)",
    "Simples completo (Emenda 03, A0)",
    "Adiamento da CBS, do IBS e do IS (01 e 02/2027)",
)

#: Domínio da Emenda 02 §2. As capacidades ficam fora de `CAPACIDADES_UNIVERSAIS`, que é indexada por posição.
DOMINIO_INTEGRA_CONTADOR = "Integra Contador"
#: Tipos de caminho do catálogo oficial: Consultar = leitura; Emitir = geração de guia ou documento (DAS, DARF,
#: relatório, certificado, comprovante); Declarar = transmissão (ato oficial perante a Receita).
CAPACIDADES_INTEGRA_CONTADOR: tuple[str, ...] = (
    "leitura",
    "geração de guia",
    "transmissão",
    "apoio",
    "conector comum",
)

#: Capacidades de operação (V7 E15). Tupla própria: `CAPACIDADES_UNIVERSAIS` é indexada por posição (os
#: requisitos de backend §10 saem de `[25:]`), então acrescentar ali mudaria as células de backend.
CAPACIDADES_OPERACAO: tuple[str, ...] = (
    "backup e restore com integridade, RPO e RTO medidos",
    "métricas HTTP com rótulo de rota fiel",
    "logs sem PII nem segredo",
    "contexto de trace (W3C) e log correlacionado",
    "tracing distribuído com spans e exportação (OTLP)",
    "imagem Docker AMD64 e ARM64 com smoke",
    "compose sem banco e Redis expostos",
    "carga multi-instância com p50/p95/p99 e zero número duplicado",
    "teste de mutação (≥80% críticos, ≥60% demais)",
)


@dataclass(frozen=True)
class Celula:
    documento: str
    capacidade: str
    implementacao: Implementacao
    validacao: Validacao = Validacao.NONE
    dependencia: Dependencia = Dependencia.NONE
    evidencia: str = ""
    nota: str = ""
    fonte: str = ""
    escopo: Escopo = field(default_factory=lambda: Escopo())
    mapeamento_escopo: MapeamentoEscopo = MapeamentoEscopo.PENDENTE


@dataclass(frozen=True)
class Escopo:
    """Recorte fiscal/operacional da célula; campos ausentes significam agregado, não cobertura universal."""

    identidade: str = ""
    uf: str = ""
    municipio: str = ""
    ambiente: str = ""
    versao: str = ""
    padrao: str = ""
    consumidor: str = ""
    regime: str = ""
    tributo: str = ""
    operacao: str = ""
    direcao: str = ""
    requisito: str = ""
    vigencia: str = ""
    relacao: str = ""
    documento_fiscal: str = ""


def _c(
    documento: str,
    capacidade: str,
    implementacao: Implementacao,
    validacao: Validacao = Validacao.NONE,
    dependencia: Dependencia = Dependencia.NONE,
    evidencia: str = "",
    nota: str = "",
    fonte: str = "",
    escopo: Escopo | None = None,
    mapeamento_escopo: MapeamentoEscopo = MapeamentoEscopo.PENDENTE,
) -> Celula:
    return Celula(
        documento,
        capacidade,
        implementacao,
        validacao,
        dependencia,
        evidencia,
        nota,
        fonte,
        escopo or Escopo(),
        mapeamento_escopo,
    )


_PADRAO_AGREGADO = re.compile(
    r"\b(?:todos?|todas?|qualquer|universais?|agregad[oa]s?|nao classificado|por documentar)\b"
)


def _valor_nao_enumerado(valor: str) -> bool:
    normalizado = unicodedata.normalize("NFKD", valor.casefold())
    sem_acentos = "".join(
        caractere for caractere in normalizado if not unicodedata.combining(caractere)
    )
    return bool(_PADRAO_AGREGADO.search(sem_acentos))


def _eixos_obrigatorios(celula: Celula) -> tuple[str, ...]:
    """Eixos que precisam estar discriminados antes de contar uma célula como mapeada."""
    if celula.documento in ("NFS-e municipal (ABRASF)", "NFS-e municipal por padrão"):
        return ("identidade", "uf", "municipio", "ambiente", "padrao", "versao", "operacao")
    if celula.documento == "Motor tributário universal":
        return ("identidade", "uf", "regime", "tributo", "operacao", "vigencia")
    if celula.documento == "Recebidas e tomadas":
        return ("uf", "identidade", "direcao", "ambiente", "versao", "operacao")
    if celula.documento == "Multiconsumidor":
        return ("consumidor", "relacao")
    if celula.documento == "Capacidades de backend (V7 §10)":
        if celula.escopo.requisito == "V7 §10.1":
            return ("uf", "identidade", "direcao", "ambiente", "versao", "operacao", "requisito")
        if celula.escopo.requisito == "V7 §10.2":
            return ("consumidor", "identidade", "operacao", "requisito")
        if celula.escopo.requisito == "V7 §10.3":
            return ("uf", "municipio", "requisito")
        if celula.escopo.requisito == "V7 §10.4":
            return ("uf", "identidade", "ambiente", "requisito")
        if celula.escopo.requisito == "V7 §10.5":
            return ("identidade", "operacao", "requisito")
        if celula.escopo.requisito == "V7 §10.6":
            return ("uf", "regime", "tributo", "operacao", "vigencia", "requisito")
        if celula.escopo.requisito == "V7 §10.7":
            return ("consumidor", "relacao", "operacao", "requisito")
        if celula.escopo.requisito == "V7 §10.8":
            return ("ambiente", "versao", "requisito")
        if celula.escopo.requisito == "V7 §10.9":
            return ("consumidor", "identidade", "operacao", "requisito")
        if celula.escopo.requisito == "V7 §10.10":
            return ("uf", "identidade", "documento_fiscal", "requisito")
        return ()
    if celula.documento in DOCUMENTOS:
        return ("identidade", "uf", "ambiente", "versao", "operacao")
    return ()


def _validar_mapeamento_escopo(celula: Celula) -> list[str]:
    """Recusa `COMPLETO` sem fonte ou com agregados que escondem eixos da missão."""
    if celula.mapeamento_escopo is not MapeamentoEscopo.COMPLETO:
        return []

    rotulo = f"{celula.documento} x {celula.capacidade}"
    erros: list[str] = []
    if not celula.fonte.strip():
        erros.append(f"{rotulo}: mapeamento completo sem fonte rastreável")
    elif not celula.fonte.startswith("https://") and not (RAIZ / celula.fonte).is_file():
        erros.append(f"{rotulo}: fonte de mapeamento não é URL HTTPS nem arquivo existente")

    if celula.documento == "Capacidades de backend (V7 §10)" and not re.fullmatch(
        r"V7 §10\.(?:[1-9]|10)", celula.escopo.requisito
    ):
        erros.append(f"{rotulo}: requisito de backend desconhecido: {celula.escopo.requisito!r}")
    eixos = _eixos_obrigatorios(celula)
    ausentes = [nome for nome in eixos if not getattr(celula.escopo, nome).strip()]
    agregados = [
        nome for nome in eixos if _valor_nao_enumerado(getattr(celula.escopo, nome).strip())
    ]
    if ausentes:
        erros.append(f"{rotulo}: mapeamento completo sem eixos {', '.join(ausentes)}")
    if agregados:
        erros.append(f"{rotulo}: eixos ainda agregados: {', '.join(agregados)}")

    if celula.escopo.uf and celula.escopo.uf not in _UFS_IBGE:
        erros.append(f"{rotulo}: UF não consta em data/ibge_ufs.json: {celula.escopo.uf!r}")
    if celula.escopo.municipio:
        if len(celula.escopo.municipio) != 7 or not celula.escopo.municipio.isdigit():
            erros.append(f"{rotulo}: município deve ser código IBGE de 7 dígitos")
        elif celula.escopo.municipio not in _CODIGOS_MUNICIPIOS_IBGE:
            erros.append(f"{rotulo}: município não consta em data/ibge_municipios.json")
    if celula.escopo.documento_fiscal and celula.escopo.documento_fiscal not in DOCUMENTOS:
        erros.append(f"{rotulo}: documento fiscal desconhecido: {celula.escopo.documento_fiscal!r}")
    return erros


#: Provas de integração pela rota real com PostgreSQL real e transporte falso (nada sai da máquina): geração
#: conferida campo a campo, XSD oficial carregado pelo teste, assinatura verificada sem `signxml` contra o
#: certificado de TESTE e armazenamento relido depois de descartar o pool, com isolamento entre tenants.
_NOTA_SITUACAO_IMPRESSA = (
    '; documento cancelado ou substituído sai com a marca d\'água, e situação incerta, com "SITUAÇÃO A CONFIRMAR" '
    "(tests/test_impressos_situacao.py: todo modelo e todo caminho de PDF; tests/test_impressos_substituida.py: "
    "substituta emitida pela rota; tests/test_impressos_consulta.py: consulta 101, 102, 151 ou 155; "
    "tests/test_impressos_sinal_da_consulta.py: evento listado e confirmação do emitente; "
    "tests/test_impressos_consulta_trilha.py: trilha do cancelamento achado e nota sem resposta já cancelada; "
    "docs/DECISOES.md, 2026-12-26)"
)
_EVIDENCIA_INTEGRACAO_NFSE = "tests/test_integracao_nfse_nacional.py"
_EVIDENCIA_INTEGRACAO_NFE = "tests/test_integracao_nfe_nfce.py"
_EVIDENCIA_INTEGRACAO_TRANSPORTES = "tests/test_integracao_transportes.py"
_EVIDENCIA_CONTINGENCIA_CTE = "tests/test_contingencia_cte.py"
_EVIDENCIA_SUBSTITUICAO_NFSE = "tests/test_nfse_substituicao_nacional.py"

_CELULAS_NFSE_NACIONAL = (
    _c(
        "NFS-e nacional",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_NFSE,
        nota=(
            "POST /v1/emissoes: a DPS que sai para o dublê da SEFIN é conferida campo a campo contra pedido e "
            "configuração fiscal, passa no DPS_v1.02.xsd e na verificação independente da assinatura. Leiaute "
            "1.02 em homologação e em produção (desde 08/12/2026, 20h; ADR 0017): a emissão registra a leitura da NFS-e "
            "(tests/test_nfse_leiaute_102_servico.py e tests/test_nfse_homologacao_102.py); grupos da "
            "NT 009 (vAjusteBC, atvEvento, imovel, bensMoveis, condominios) e obra recebidos em /v1/emissoes e na "
            "substituição, conferidos antes da reserva de número e validados no XSD (tests/test_emissoes_grupos_nt009.py "
            "e tests/test_nfse_obra.py). Rota, "
            "opSimpNac e alíquota pelo regime da data de competência, declarado com vigência no cadastro; data sem regime "
            "conhecido é recusada (tests/test_contrato_v2_nfse_conteudo.py)"
        ),
    ),
    _c(
        "NFS-e nacional",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        evidencia="docs/REFERENCIAS.md",
        nota=(
            "XSD da DPS 1.01 aceito pela SEFIN na autorização real (§15). 1.02: DPS e pedidos de evento "
            "validados localmente no XSD v1.02 oficial (tests/test_nfse_leiaute_102.py); nenhum "
            "documento 1.02 foi transmitido"
        ),
    ),
    _c(
        "NFS-e nacional",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        evidencia="docs/REFERENCIAS.md",
        nota="assinatura aceita na autorização real (§15); DPS 1.02 assinada valida no XSD v1.02 (local)",
    ),
    _c(
        "NFS-e nacional",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        Dependencia.AUTORIZACAO_DO_DONO,
        "docs/REFERENCIAS.md",
        (
            "Produção Restrita (tpAmb=2) real, leiaute 1.01; produção (tpAmb=1) nunca exercitada, por A6. "
            "A Produção Restrita recebe o 1.02 nos endereços de sempre, e nenhum 1.02 foi transmitido por este motor. "
            "Endpoints 1.02 de produção (sefin.nfse.gov.br/v2, adn.nfse.gov.br/v2) só cadastrados, sem chamada; "
            "rotas relativas inferidas (Swagger v2 exige certificado)"
        ),
    ),
    _c(
        "NFS-e nacional",
        "autorização síncrona",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        evidencia="docs/REFERENCIAS.md",
        nota="cStat 100 em Produção Restrita (1.01); 1.02 só com o dublê",
    ),
    _c(
        "NFS-e nacional",
        "autorização assíncrona",
        Implementacao.NOT_APPLICABLE,
        fonte="Manual NFS-e nacional: autorização síncrona por DPS; não há lote/recibo",
    ),
    _c(
        "NFS-e nacional",
        "consulta de recibo",
        Implementacao.NOT_APPLICABLE,
        fonte="Manual NFS-e nacional: não há recibo de lote no padrão nacional",
    ),
    _c(
        "NFS-e nacional",
        "consulta por chave/situação",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        evidencia="tests/test_nfse_servico.py",
        nota="1.01 em Produção Restrita; consulta 1.02 só com transporte falso",
    ),
    _c(
        "NFS-e nacional",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        evidencia="tests/test_cancelamento.py",
        nota=(
            "ciclo real (1.01): emitir → consultar → cancelar. 1.02: em homologação sempre, em produção na "
            "versão da nota; chave com série e código alfanumérico, validado no pedRegEvento_v1.02.xsd (local)"
        ),
    ),
    _c(
        "NFS-e nacional",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia=_EVIDENCIA_SUBSTITUICAO_NFSE,
        nota=(
            "POST /v1/emissoes/{id}/substituicao: DPS com subst (chSubstda, cMotivo, xMotivo) e a competência da "
            "substituída, validada no DPS_v1.02.xsd; o 105102 é do Sistema Nacional (Anexo II v1.02, autor "
            "MEmis) e o motor nunca o envia. Regras locais do Anexo I v1.02 (E0042, E0046, E0050 com teto de 2 "
            "anos, E0059 a E0064, E0070/E0072, E0078); substituta gravada antes da rede, antiga cancelada só "
            "com a substituta autorizada trazendo a chave dela, nenhuma trava durante a rede, uma substituta por "
            "vez; prova do 105102 guardada; webhooks nfse.autorizada (com substitui) e nfse.substituida; DANFSe "
            "da substituta com a chave substituída; as duas pontas em GET /v1/emissoes/{id}. Só com o dublê da "
            "SEFIN: nenhuma substituição real em Produção Restrita"
        ),
        escopo=Escopo(operacao="substituição"),
    ),
    _c(
        "NFS-e nacional",
        "carta de correção",
        Implementacao.NOT_APPLICABLE,
        fonte="Manual NFS-e nacional: correção é por substituição, não por CC-e",
    ),
    _c(
        "NFS-e nacional",
        "inutilização",
        Implementacao.NOT_APPLICABLE,
        fonte="Manual NFS-e nacional: numeração de DPS não tem inutilização",
    ),
    _c(
        "NFS-e nacional",
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        fonte="Padrão nacional da NFS-e não define manifestação do destinatário",
    ),
    _c(
        "NFS-e nacional",
        "distribuição DF-e",
        Implementacao.IN_PROGRESS,
        Validacao.TESTED_LOCAL,
        Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        evidencia="tests/test_adapter_descodificacao.py",
        nota=(
            "só o cliente do ADN (GET /contribuintes/DFe/{NSU}?lote=true, cnpjConsulta) com o corpo da "
            "implementação de referência; sem rota, sem controle de NSU nem visão em /v2/recebidos (que "
            "responde 501 MODELO_SEM_MOTOR). Bloqueado pela D31 (docs/DEPENDENCIAS-DO-DONO.md): o Manual dos "
            "Contribuintes da API do ADN v1.1 não traz o corpo da resposta e o Swagger exige certificado "
            "ICP-Brasil; pesquisa no REQ-19 do manifesto. Rebaixado de IMPLEMENTED: a capacidade nos outros "
            "documentos inclui o controle de NSU, que aqui não existe"
        ),
    ),
    _c(
        "NFS-e nacional",
        "contingência",
        Implementacao.NOT_APPLICABLE,
        evidencia="tests/test_nfse_contingencia_nao_aplicavel.py",
        fonte=(
            "XSD oficial da NFS-e nacional 1.01 e 1.02 (sources/oficiais, pacotes do manifesto): TSTipoEmissao "
            "só tem '1 - Emissão normal no modelo da NFS-e Nacional' e '2 - Emissão original em leiaute próprio "
            "do município com transcrição', e o TCInfDPS não tem tpEmis, dhCont nem xJust; FAQ NFS-e v1.5, "
            "18.5: na falha de transmissão, 'simplesmente tente uma nova transmissão'"
        ),
    ),
    _c(
        "NFS-e nacional",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia=_EVIDENCIA_INTEGRACAO_NFSE,
        nota=(
            "GET /v1/emissoes/{id}/danfse desenha o PDF do XML gravado (texto do PDF com chave, prestador, "
            "descrição e valor do pedido; outro tenant recebe 404); fidelidade campo a campo contra o gerador "
            "oficial da Receita em tests/test_danfse_oraculo_oficial.py. Cabeçalho DANFSe v2.1 (NT 008 v1.03.01); "
            "bloco Simples Nacional depende da Release 4 e DANFSe Especial (99.02 a 99.05) do gerador oficial"
            + _NOTA_SITUACAO_IMPRESSA
        ),
    ),
    _c(
        "NFS-e nacional",
        "representação (PDF)",
        Implementacao.IN_PROGRESS,
        Validacao.TESTED_LOCAL,
        Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        evidencia="tests/test_nfse_danfse_adn.py",
        nota=(
            "PDF oficial do ADN, desligado por padrão: cliente, dublê e rota prontos, e nenhuma chamada sem "
            "NFSE_DANFSE_BASE_URL_<AMBIENTE> do operador (o DANFSe sai da geração própria, motivo rota-sem-fonte). "
            "Depende da documentação oficial da API do DANFSe; pesquisa 2026-12-19: o manual do ADN v2.1, seção 1.5.2, "
            "dá só a rota relativa /danfse/{chaveAcesso}, e a página oficial das APIs "
            "(F-ADN-APIS-ENDERECOS-20261231) não lista a do DANFSe"
        ),
        escopo=Escopo(operacao="DANFSe oficial do ADN"),
    ),
    _c(
        "NFS-e nacional",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_NFSE,
        nota=(
            "DPS gravada byte a byte igual à que saiu, relida depois de descartar o pool; XML autorizado de "
            "GET /v1/emissoes/{id} igual ao gravado; outro tenant recebe 404"
        ),
    ),
    _c(
        "NFS-e nacional",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_concorrencia_numeracao.py",
        nota="UPDATE ... RETURNING, provado com dois contextos de banco",
    ),
)

#: Leiaute 1.02 da NFS-e nacional (NT 009 v1.02, Releases 1 a 3; ADR 0017). As células-base acima, sem escopo,
#: são as que a Produção Restrita exercitou no 1.01; nenhum 1.02 foi transmitido por este motor, em nenhum
#: ambiente, então aqui o teto é transporte falso e XSD oficial.
_ESCOPO_NFSE_102 = Escopo(versao="1.02")
_EVIDENCIA_LEIAUTE_102 = "tests/test_nfse_leiaute_102.py"
_EVIDENCIA_LEIAUTE_102_SERVICO = "tests/test_nfse_leiaute_102_servico.py"

_CELULAS_NFSE_NACIONAL_102 = (
    _c(
        "NFS-e nacional",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_LEIAUTE_102_SERVICO,
        nota=(
            "emissão em homologação sai sempre 1.02 (tests/test_nfse_homologacao_102.py) e, em produção, desde "
            "08/12/2026, 20h (NFSE_VERSAO_LEIAUTE_PRODUCAO, 1.01 só como escolha explícita); evento autorizada registra versão, série na chave e emitRepres. Grupos da "
            "NT 009 montados e validados no XSD e recebidos em /v1/emissoes (ajuste_bc, atividade_evento, imovel, "
            "bens_moveis, condominios)"
        ),
        escopo=_ESCOPO_NFSE_102,
    ),
    _c(
        "NFS-e nacional",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia=_EVIDENCIA_LEIAUTE_102,
        nota="DPS e pedRegEvento validados no XSD v1.02 oficial (src/notasbr/schemas/nfse-1.02, byte a byte do ZIP)",
        escopo=_ESCOPO_NFSE_102,
    ),
    _c(
        "NFS-e nacional",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia=_EVIDENCIA_LEIAUTE_102,
        nota="DPS 1.02 assinada com certificado de teste valida no XSD v1.02",
        escopo=_ESCOPO_NFSE_102,
    ),
    _c(
        "NFS-e nacional",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia=_EVIDENCIA_LEIAUTE_102,
        nota=(
            "endpoints sefin.nfse.gov.br/v2 e adn.nfse.gov.br/v2 cadastrados sem chamada real; rotas relativas "
            "inferidas das do 1.01 (Swagger v2 exige certificado); cliente recusa documento de outra versão; "
            "só existe em produção (A6)"
        ),
        escopo=_ESCOPO_NFSE_102,
    ),
    _c(
        "NFS-e nacional",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_LEIAUTE_102_SERVICO,
        nota="pedido na versão da nota (chave com série e código alfanumérico), validado no pedRegEvento_v1.02.xsd",
        escopo=_ESCOPO_NFSE_102,
    ),
    _c(
        "NFS-e nacional",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia="tests/test_nfse_substituicao_102.py",
        nota=(
            "substituta sai 1.02 em homologação e em produção e valida no DPS_v1.02.xsd, para nota 1.02 e para nota 1.01 (a chave "
            "do 1.01 cabe no TSChaveNFSe do 1.02); nota 1.02 com DPS 1.01 é recusada antes do envio; trava de "
            "produção antes de tudo. Só com o dublê da SEFIN"
        ),
        escopo=Escopo(versao="1.02", operacao="substituição"),
    ),
    _c(
        "NFS-e nacional",
        "geração",
        Implementacao.NOT_STARTED,
        dependencia=Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        nota=(
            "Release 4 (Simples Nacional, NT 009 v1.02 item 2.4; produção em 24/12/2026): opSimpNac 4, "
            "regApIBSCBSSN, cAtvSN, vReceitaBrutaSN e gTribSN estão no texto da NT, mas não no XSD v1.02 "
            "(08/12/2026) nem no Anexo I v1.02 (10/12/2026) — TSOpSimpNac só tem 1, 2 e 3. Depende da "
            "publicação do XSD/Anexo da Release 4"
        ),
        escopo=Escopo(versao="1.02", regime="Simples Nacional (Release 4)"),
    ),
)

#: Evidência da rota municipal ABRASF 2.04 ligada ao fluxo de emissão (transporte falso com retornos no
#: leiaute oficial, validados na errata do XSD 2.04) e do transporte mTLS do tenant contra servidor local.
_EVIDENCIA_ABRASF_FLUXO = "tests/test_nfse_emissao_municipal.py"
_EVIDENCIA_ABRASF_MTLS = "tests/test_abrasf204_transporte_tenant.py"
_EVIDENCIA_ABRASF_LOTE = "tests/test_nfse_lote_municipal.py"
#: Prova de que o padrão 2.04 não traz a operação: lê o WSDL e o XSD oficiais versionados.
_EVIDENCIA_ABRASF_ESCOPO = "tests/test_abrasf204_escopo_wsdl.py"
_FONTE_ABRASF_WSDL = (
    "WSDL oficial ABRASF 2.04 (sources/oficiais/abrasf-nfse-2.04/ABRASF-NFSe-2.04-wsdl.zip, nfse.wsdl): "
    "o portType tem só GerarNfse, RecepcionarLoteRps, RecepcionarLoteRpsSincrono, CancelarNfse, "
    "SubstituirNfse, ConsultarLoteRps, ConsultarNfsePorRps, ConsultarNfseServicoPrestado, "
    "ConsultarNfseServicoTomado e ConsultarNfsePorFaixa; o manual 2.04 lista as mesmas funcionalidades "
    "(7.2.1 a 7.2.10)"
)
_NOTA_SEM_ENDPOINT = (
    "cadastro versionado (data/nfse-municipios-abrasf.json) sem endpoint municipal confirmado: nenhuma "
    "prefeitura exercitada"
)

_CELULAS_NFSE_MUNICIPAL = (
    _c(
        "NFS-e municipal (ABRASF)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_ABRASF_FLUXO,
        nota="RPS 2.04 montado da fatura (GerarNfseEnvio) e validado na errata do XSD oficial antes de sair",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_ABRASF_FLUXO,
        nota=(
            "errata compilável do XSD oficial 2.04 (F-ABRASF-2.04-XSD em sources/manifest.yaml); envio e "
            "retorno validados no fluxo, e envio fora do leiaute não sai"
        ),
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_ABRASF_FLUXO,
        nota="RPS e pedido de cancelamento assinados (XMLDSig, manual 7.3.3/7.3.5); aceite municipal não exercitado",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CONTRATO_MUNICIPAL,
        evidencia=_EVIDENCIA_ABRASF_MTLS,
        nota="mTLS com o A1 do tenant e SOAPAction contra servidor HTTPS local; "
        + _NOTA_SEM_ENDPOINT,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "autorização síncrona",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CONTRATO_MUNICIPAL,
        evidencia=_EVIDENCIA_ABRASF_FLUXO,
        nota="GerarNfse, na v1 e em POST /v2/nfse-municipal/documentos, com os tributos no pedido "
        "(tests/test_nfse_municipal_v2.py); desfecho ambíguo consultado por RPS antes de concluir; "
        + _NOTA_SEM_ENDPOINT,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "autorização assíncrona",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CONTRATO_MUNICIPAL,
        evidencia=_EVIDENCIA_ABRASF_LOTE,
        nota=(
            "POST /v1/nfse/lotes-rps e POST /v2/nfse-municipal/lotes: RecepcionarLoteRps com RPS e lote assinados e validados no XSD "
            "antes de sair (um erro rejeita o lote inteiro, manual 5.2), protocolo persistido "
            "(nfse_lotes_municipais) e desfecho ambíguo consultado por RPS antes de qualquer conclusão, "
            "sem reenvio. O lote síncrono tem célula própria. " + _NOTA_SEM_ENDPOINT
        ),
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "consulta de recibo",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CONTRATO_MUNICIPAL,
        evidencia=_EVIDENCIA_ABRASF_LOTE,
        nota=(
            "POST /v1/nfse/lotes-rps/{id}/consultar: ConsultarLoteRps pelo protocolo, uma consulta por "
            "chamada até a situação 3 ou 4 (1 e 2 mantêm o lote enviado); as NFS-e são conferidas contra "
            "os RPS enviados. O 2.04 não tem ConsultarSituacaoLoteRps: a situação vem na própria "
            "ConsultarLoteRpsResposta. " + _NOTA_SEM_ENDPOINT
        ),
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "consulta por chave/situação",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CONTRATO_MUNICIPAL,
        evidencia=_EVIDENCIA_ABRASF_FLUXO,
        nota=(
            "ConsultarNfsePorRps (a nota municipal não tem chave de acesso): recuperação do ambíguo, "
            "reconciliação e varredor; " + _NOTA_SEM_ENDPOINT
        ),
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CONTRATO_MUNICIPAL,
        evidencia=_EVIDENCIA_ABRASF_FLUXO,
        nota=(
            "CancelarNfse com os códigos 1 a 5 do XSD 2.04, na v1 e em /v2/nfse-municipal; ambíguo confirmado por "
            "ConsultarNfsePorRps; " + _NOTA_SEM_ENDPOINT
        ),
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "carta de correção",
        Implementacao.NOT_APPLICABLE,
        evidencia=_EVIDENCIA_ABRASF_ESCOPO,
        fonte=_FONTE_ABRASF_WSDL
        + "; o padrão não tem carta de correção: a NFS-e gerada não é alterada, só cancelada ou substituída (manual 5.1; SubstituirNfse, 7.2.5)",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "inutilização",
        Implementacao.NOT_APPLICABLE,
        evidencia=_EVIDENCIA_ABRASF_ESCOPO,
        fonte=_FONTE_ABRASF_WSDL
        + "; o padrão não tem inutilização: a numeração do RPS é do contribuinte (manual 5.2) e não é reservada junto à administração",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        evidencia=_EVIDENCIA_ABRASF_ESCOPO,
        fonte=_FONTE_ABRASF_WSDL
        + "; o padrão não tem manifestação do destinatário: o tomador só aparece nas consultas de serviços tomados (manual 7.2.9)",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "distribuição DF-e",
        Implementacao.NOT_APPLICABLE,
        evidencia=_EVIDENCIA_ABRASF_ESCOPO,
        fonte=_FONTE_ABRASF_WSDL
        + "; o padrão não tem distribuição por NSU: só consultas por filtro (ConsultarNfseServicoPrestado, ServicoTomado e PorFaixa, manual 7.2.8 a 7.2.10), que não distribuem documentos e ficam nas células de consulta (serviços prestados, tomados e faixa)",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "contingência",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
        evidencia=_EVIDENCIA_ABRASF_ESCOPO,
        nota=(
            "o manual 2.04 (capítulo 4) prevê o RPS como contingência, a critério de cada administração "
            "municipal, com conversão em NFS-e no prazo da legislação municipal: o prazo e a circulação "
            "do RPS são do município e não estão em fonte versionada. A conversão (lote de RPS) existe em "
            "POST /v1/nfse/lotes-rps; emitir RPS com o webservice fora do ar não está implementado"
        ),
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "representação (PDF)",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
        evidencia=_EVIDENCIA_ABRASF_FLUXO,
        nota=(
            'o manual 2.04 define só o XML (a nota fica "disponível para consulta e visualização", '
            "6.1.1 e 6.1.7) e nenhum leiaute de impressão: cada prefeitura tem o seu, e nenhum está em fonte "
            "versionada, então nenhum é inventado. DANFSe nacional recusado (422) para a nota ABRASF: com "
            "o XML 2.04 sairia em branco"
        ),
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_ABRASF_FLUXO,
        nota="CompNfse, envio assinado e referência do RPS/prestador gravados com a fatura",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_ABRASF_FLUXO,
        nota=(
            "número do RPS pelo contador da configuração fiscal (UPDATE ... RETURNING), o mesmo da DPS, "
            "com concorrência provada em tests/test_concorrencia_numeracao.py"
        ),
    ),
)

_EVIDENCIA_PRODUTOR = "tests/test_produtor_rural_rotas.py"
_ESCOPO_PRODUTOR = Escopo(identidade="emitente CPF (produtor rural)")
_NT_2018_001 = "NT 2018.001 v1.10"


def _celulas_emitente_cpf(documento: str, nt: str) -> tuple[Celula, ...]:
    """Produtor rural pessoa física: o que a NT permite sai pelas rotas; o que ela não prevê é N/A com o item."""
    rotas = (
        "/v1/nfe/gerar e /v1/nfe/emitir"
        if documento.startswith("NF-e")
        else "/v1/nfce/gerar e /v1/nfce/emitir"
    )
    celulas = [
        _c(
            documento,
            "geração",
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            evidencia=_EVIDENCIA_PRODUTOR,
            nota=(
                f"{rotas} e /v2: série 920-969 amarrada ao CPF, UF e IE em PUT /v1/me/produtores-rurais/{{serie}} "
                f"(migration 0071), CPF com zeros na chave, emit/CPF, e-CPF conferido pelo CPF do DOC-ICP-04 (F03A, "
                f"227), contador por (tenant, série); transporte falso, queda, repetição, outro tenant e CPF/CNPJ de "
                f"mesmas 14 posições testados ({nt}). Motor e golden em tests/test_nfe_emitente_cpf.py"
            ),
            escopo=_ESCOPO_PRODUTOR,
        ),
        _c(
            documento,
            "cancelamento",
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            evidencia=_EVIDENCIA_PRODUTOR,
            nota=(
                "autor CPF no evento (leiauteEvento_v1.00, CNPJ ou CPF), assinado pelo e-CPF do emitente "
                f"({_NT_2018_001}, 10.1); e-CPF de outro CPF recusado com CERTIFICADO_CPF_DIVERGENTE"
            ),
            escopo=_ESCOPO_PRODUTOR,
        ),
        _c(
            documento,
            "inutilização",
            Implementacao.NOT_APPLICABLE,
            evidencia=_EVIDENCIA_PRODUTOR,
            fonte=(
                f"{_NT_2018_001}, 6.1: 'O controle de Inutilização de Numeração não será aplicado para o emitente "
                "pessoa física' (o leiaute do pedido não prevê CPF); I02a recusa a série 910-969 (266)"
            ),
            nota="POST /v1/nfe/inutilizacao e /v2/{modelo}/inutilizacoes recusam com 422 EMITENTE_CPF_NAO_SUPORTADO",
            escopo=_ESCOPO_PRODUTOR,
        ),
    ]
    if documento.startswith("NF-e"):
        celulas += [
            _c(
                documento,
                "carta de correção",
                Implementacao.IMPLEMENTED,
                Validacao.TESTED_INTEGRATION,
                evidencia=_EVIDENCIA_PRODUTOR,
                nota=f"autor CPF no evento 110110, assinado pelo e-CPF ({_NT_2018_001}, 11.1)",
                escopo=_ESCOPO_PRODUTOR,
            ),
            _c(
                documento,
                "contingência",
                Implementacao.NOT_APPLICABLE,
                evidencia=_EVIDENCIA_PRODUTOR,
                fonte=(
                    f"{_NT_2018_001}, 13.1: 'o ambiente de contingência do EPEC não será disponibilizado para este "
                    "tipo de emitente'; P12-32 (EPEC só na série 0-889, 266)"
                ),
                nota="tpEmis 4 com emitente CPF recusado com 422 EMITENTE_CPF_NAO_SUPORTADO",
                escopo=Escopo(
                    identidade="emitente CPF (produtor rural)", operacao="EPEC (tpEmis 4)"
                ),
            ),
            _c(
                documento,
                "contingência",
                Implementacao.IMPLEMENTATION_PENDING,
                dependencia=Dependencia.OUTRA_DEPENDENCIA,
                evidencia=_EVIDENCIA_PRODUTOR,
                nota=(
                    "dependência externa: CCC (Cadastro Centralizado de Contribuintes) com o credenciamento do emitente "
                    f"pessoa física, de que {_NT_2018_001}, 2.4.4, faz depender a SVC; até lá tpEmis 6/7 com emitente "
                    "CPF é recusado com 422 EMITENTE_CPF_NAO_SUPORTADO"
                ),
                escopo=Escopo(
                    identidade="emitente CPF (produtor rural)", operacao="SVC (tpEmis 6 e 7)"
                ),
            ),
        ]
    if documento.startswith("NF-e"):
        celulas += [
            _c(
                documento,
                "distribuição DF-e",
                Implementacao.IMPLEMENTED,
                Validacao.TESTED_INTEGRATION,
                evidencia="tests/test_recebidos_cpf.py",
                nota=(
                    "POST /v2/recebidos/sincronizar com e-CPF: distDFeInt com CPF (NT 2014.002 v1.40, 3.4.2, A06; H05 "
                    "472: só o CPF do certificado), CPF cadastrado no tenant; NSU, espera e trava por (tipo, documento) "
                    "na migration 0072, sem confundir o CPF com o CNPJ de mesmos dígitos; lista, controle, detalhe, XML e "
                    "webhook com o CPF mascarado"
                ),
                escopo=Escopo(identidade="interessado CPF (pessoa física)"),
            ),
            _c(
                documento,
                "manifestação do destinatário",
                Implementacao.IMPLEMENTED,
                Validacao.TESTED_INTEGRATION,
                evidencia="tests/test_recebidos_cpf.py",
                nota=(
                    "POST /v2/recebidos/{chave}/manifestacao do destinatário pessoa física: autor CPF (NT 2020.001 v1.60, "
                    "P11), assinado pelo e-CPF do mesmo CPF; e-CPF de outro CPF recusado"
                ),
                escopo=Escopo(identidade="interessado CPF (pessoa física)"),
            ),
            _c(
                documento,
                "geração",
                Implementacao.IMPLEMENTED,
                Validacao.TESTED_INTEGRATION,
                evidencia="tests/test_eventos_rtc_cpf.py",
                nota=(
                    "eventos da reforma (NT 2026.011 v1.00) com autor CPF: os 7 gerados (112110, 112120, 112130, 112140, "
                    "112150, 211122, 211134) aceitam CPF (P10/P11 e regra 'CNPJ/CPF do Autor' de cada seção), validados no "
                    "XSD; autor = titular do e-CPF, cadastrado no tenant"
                ),
                escopo=Escopo(
                    identidade="emitente CPF (produtor rural)",
                    operacao="eventos da reforma (autor CPF)",
                ),
            ),
        ]
    return tuple(celulas)


def _celula_vinculacao_nfe(documento: str) -> Celula:
    """110300 e o cancelamento dele pelo evento genérico 110001: os mesmos na NF-e e na NFC-e."""
    slug = "nfe" if documento.startswith("NF-e") else "nfce"
    return _c(
        documento,
        "vinculação de pagamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_onb_102_vinculacao_evento.py",
        nota=(
            f"POST /v2/{slug}/documentos/{{referencia}}/eventos: 110300 (NT 2026.006 v1.02 §4) e cancelamento pelo evento "
            "genérico 110001 (§5 da mesma NT e NT 2026.011 v1.00 §2.32), com o detEvento nos XSD do PL_010h_v1.03, "
            "transmitidos à SVRS; P26-10 (1273) e P27-10 (1274) antes da rede; 135/136 só com prova, 573 fica "
            "situacao_incerta; rejeição, queda, reenvio, SOAP Fault, circuito aberto e repetição durante a rede. O grupo "
            "gPgtoVinc da emissão (grupo YC) em tests/test_onb_102_103_nfe_conteudo.py. Autorizador falso, sem "
            "homologação; o PL 010i não lista o 110300 no 110001 (docs/DECISOES.md)"
        ),
        escopo=Escopo(operacao="110300 e 110001", vigencia="produção 2026-12-14"),
    )


def _celulas_dos_grupos_da_nota() -> tuple[Celula, ...]:
    """Uma célula por grupo de `entrega`, `autXML`, `compra` e `det/DFeReferenciado` no /v2."""
    grupos = (
        (
            "grupo entrega",
            "tests/test_nfe_entrega_compra.py",
            "Local de entrega (grupo G) nos modelos 55 e 65: 278, 279 e 515; UF da entrega nas exceções da 693, 694, 695, "
            "698, 772 e 773; 514, 541 e 670 como aviso. Sem o país (970) e a IE (971) de quem recebe",
        ),
        (
            "grupo autXML",
            "tests/test_nfe_entrega_compra.py",
            "Até 10 autorizados (grupo GA) nos modelos 55 e 65: 323 a 326. Sem o contador exigido pela UF (486 e 487)",
        ),
        (
            "grupo compra",
            "tests/test_nfe_entrega_compra.py",
            "Nota de empenho, pedido e contrato (grupo ZB), só no modelo 55: 762; 359 como aviso. Sem 360 e 361",
        ),
        (
            "grupo DFeReferenciado",
            "tests/test_nfe_dfe_referenciado.py",
            "det/DFeReferenciado (grupo VC), só no modelo 55: 321, 679, 708, 1010, 1038, 1130, 1193, 1194, 1326, 1329 a "
            "1331, pelas datas da NT 2025.002-RTC v1.62; 1048 e 1072 como aviso. Sem 1343 e 1344, que dependem da SEFAZ",
        ),
    )
    return tuple(
        _c(
            "NF-e (55)",
            capacidade,
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CREDENCIAMENTO,
            evidencia=evidencia,
            nota=f"{nota}. Autorizador falso, sem homologação",
        )
        for capacidade, evidencia, nota in grupos
    )


_CELULAS_NFE = (
    *_celulas_dos_grupos_da_nota(),
    _c(
        "NF-e (55)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_NFE,
        nota=(
            "POST /v1/nfe/gerar e /v1/nfe/emitir: XML conferido campo a campo contra o pedido (ide, emit, dest, "
            "itens, desconto, totais). Grupos IBS/CBS por item com CST/cClassTrib em tests/test_nfe_reforma.py; CST, "
            "cClassTrib, indicadores e alíquota do ano da NF-e e da NFC-e pelas tabelas da SVRS na data de emissão "
            "(app/rtc/nfe.py, NT 2025.002-RTC v1.62 UB13-10 a UB131-30, com a rejeição; o que fica com o autorizador "
            "está no docstring) em tests/test_rtc_documentos.py e, pelas rotas, "
            "tests/test_rtc_documentos_cte_rotas.py; "
            "compra governamental (gCompraGov, gTribCompraGov, ICMSPrevistoPagtoAntecip) pelo /v2 em "
            "tests/test_nfe_compra_gov.py, com o aviso COMPRA_GOV_FORA_DO_ART_473 na alíquota contrária ao art. 473 da LC "
            "214/2025 que nenhuma regra da NT recusa; "
            "NT 2025.002-RTC v1.62 (etapa 1 da v1.60, vItem/vNFTot, nDPI, gRedBC; etapas 2 e 3 pela data de "
            "emissão) em tests/test_nfe_rtc_v161.py; eventos RTC da NT 2026.011 v1.00 (112110-112150, 211122, "
            "211134) em tests/test_nfe_eventos_rtc.py e tests/test_nfe_eventos_rtc_nt2026011.py; endereço dos eventos "
            "RTC (SVRS; AN no 211122) da página oficial em tests/test_nfe_eventos_endpoints_rotas.py. CFOP pela tabela do "
            "Portal v2.10 (app/tax/data/cfop.json, scripts.extrair_cfop --check): 770 no /v1 e no /v2; 722, 327, 328, "
            "508, 693, 694 e 698 no /v2 (tests/test_regras_cfop.py, tests/test_cfop_emissao.py, tests/test_cfop_reenvio.py). Pelo /v2, em "
            "tests/test_onb_102_103_nfe_conteudo.py: cobrança e duplicatas (grupo Y), gPgtoVinc, finNFe 1 a 4 com NFref, "
            "transporte e volumes, infCpl, vUnComLiq/vProdLiq/vProdLiqTot (NT 2026.008 v1.02), tpRegimeIBSCBS, cAtivSN e "
            "gTribSN pela tabela da NT 2026.005 v1.01 §2.3. Também pelo /v2, em tests/test_nfe_campos_comuns.py: GTIN e cBarra "
            "(NT 2021.003 v1.50), unidade tributável, NVE, nFCI, nRECOPI, infProdEmb, identProd, obsItem, tpCredPresIBSZFM, "
            "xFant, xCpl, fone, IEST, IM, CNAE, ISUF, cCIBObra, gIdentificacaoAdicional, gContranotaPR, dhSaiEnt, dPrevEntrega, "
            "retTrib, infAdFisco, obsCont, obsFisco, procRef, agropecuario e tpImp 0, 1, 2, 3 e 6 (NT 2026.002 v1.11, com o "
            "QR Code da NFC-e). Falta: cana, cIndOp (depende do grupo retirada), infProdNFF, gCred, tpImp 6 off-line e o impresso "
            "dele, IE do substituto por UF (211, sem roteiro versionado). Prefixo GS1 (882, 884), uTrib por NCM no comércio exterior "
            "(817) e os avisos do regime especial (941) e do agropecuario (309, 310, 312, 835, 836) pelas tabelas do Portal "
            "(scripts.extrair_tabelas_nfe --check) em tests/test_nfe_tabelas_portal.py; referências vedadas pela NT 2026.002 "
            "v1.11 (679, 681, 682, 924 e 375) em tests/test_nfe_referencias_vedadas.py. Combustíveis (comb, ICMS monofásico pelas "
            "tabelas do Portal e contas do gIBSCBSMono; NT 2023.001 v1.60) em tests/test_nfe_combustivel.py e "
            "tests/test_nfe_combustivel_tabelas.py; faltam as alíquotas monofásicas do IBS e da CBS, sem tabela publicada. Aviso do limite do tpImp 6 (780); 1291 a 1302 só na "
            "etapa 2 (22/02 e 22/03/2027). A 704 depende do relógio da SEFAZ e não é conferida"
        ),
    ),
    *_celulas_emitente_cpf("NF-e (55)", "NT 2018.001 v1.10"),
    _celula_vinculacao_nfe("NF-e (55)"),
    _c(
        "NF-e (55)",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_NFE,
        nota=(
            "XML da rota e envelope enviado validados no nfe_v4.00.xsd/enviNFe_v4.00.xsd oficiais (leiaute do PL "
            "010i v1.03, NT 2025.002 v1.60) carregados pelo "
            "teste; XML fora do leiaute recusado com REGRA_LEIAUTE, sem envio, sem gravar e sem consumir número "
            "(tests/test_nfe_rotas_v1_leiaute.py); dia de transmissão sem pacote instalado (NT 2025.002 v1.62, p. 6) "
            "recusado com LEIAUTE_INDISPONIVEL_NA_DATA (tests/test_leiaute_vigencia.py)"
        ),
    ),
    _c(
        "NF-e (55)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_NFE,
        nota=(
            "DigestValue e SignatureValue recalculados sem signxml com a chave pública do A1 de teste do tenant, "
            "no XML da rota e no gravado; um byte adulterado ou outro certificado invalida"
        ),
    ),
    _c(
        "NF-e (55)",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfe_emitir_rota.py",
        nota="POST /v1/nfe/emitir: idempotencia, escopo explicito, URL so da tabela oficial e concorrencia "
        "de dois clientes sem numero repetido; HOMOLOGATED so com protocolo real (D2)",
    ),
    _c(
        "NF-e (55)",
        "autorização síncrona",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfe_emitir_rota.py",
        nota="POST /v1/nfe/emitir devolve protocolo e procNFe; o 120 (autorizada com alerta, NT 2026.002 v1.11 §2) autoriza "
        "como o 100 e o 150 (tests/test_nfe_autorizada_com_alerta.py); HOMOLOGATED só com protocolo real",
    ),
    _c(
        "NF-e (55)",
        "autorização assíncrona",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfe_recibo.py",
        nota="105 guarda recibo e o desfecho vem por POST /v1/nfe/recibos/{recibo}; HOMOLOGATED só com "
        "protocolo real (D2)",
    ),
    _c(
        "NF-e (55)",
        "consulta de recibo",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfe_recibo.py",
        nota="consReciNFe validado no XSD oficial; 104 aplica protocolo e procNFe por chave, 105 não altera "
        "nada, chave de outro emitente é ignorada",
    ),
    _c(
        "NF-e (55)",
        "consulta por chave/situação",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfe_consulta.py",
        nota="GET /v1/nfe/{chave}/situacao e POST .../reconciliar (chave com tpEmis 6/7 vai à SVC que a autorizou, "
        "Anexo III §2.1.3.4 f: tests/test_nfe_svc_rotas.py) com consSitNFe validado no XSD oficial "
        "(PL 010d, REFERENCIAS §17); 217 marca NAO_CONSTA e não autoriza; status do serviço é outra coisa",
    ),
    _c(
        "NF-e (55)",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfe_eventos_transmissao.py",
        nota=(
            "evento 110111 com campos da MOC 7.0 §4.9.1, envelope validado no XSD oficial; endereço do "
            "NFeRecepcaoEvento por UF do emitente e ambiente do documento (27 UF x 2) da página oficial "
            "Relação de Serviços Web, nas rotas reais (tests/test_nfe_eventos_endpoints_rotas.py); NF-e autorizada "
            "na SVC (tpEmis 6/7) é cancelada na SVC-AN/SVC-RS que a autorizou, com o circuito dela (Anexo III "
            "§2.1.3.4 c; tests/test_nfe_svc_rotas.py); "
            "HOMOLOGATED depende de credenciamento (D2)"
        ),
    ),
    _c(
        "NF-e (55)",
        "carta de correção",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfe_eventos_transmissao.py",
        nota=(
            "evento 110110 com xCorrecao e xCondUso literal (§4.10.1); sequência por tipo; mesmo endereço "
            "oficial por UF e ambiente do cancelamento, também para a NF-e da SVC (a SVC não atende CC-e, "
            "§2.1.3.4 d); HOMOLOGATED depende de credenciamento (D2)"
        ),
    ),
    *(
        _c(
            documento,
            capacidade,
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CERTIFICADO_A1,
            evidencia="tests/test_contrato_v2_econf.py",
            nota=(
                f"evento {codigo} da NT 2024.002 v1.00 por POST /v2/{modelo}/documentos/{{referencia}}/eventos ({tipo}); "
                f"{destino}; {regras}; envelope e procEvento no XSD do Evento_Econf_v1.00; sucesso, rejeição, queda, "
                "SOAP Fault, 573, repetição que reenvia o mesmo XML, reconsulta e simulação. Transporte falso; sem "
                "homologação"
            ),
            escopo=Escopo(operacao=f"evento {codigo} ({nome})"),
        )
        for documento, modelo, destino in (
            ("NF-e (55)", "nfe", "sempre na SVRS, com cOrgao 92"),
            (
                "NFC-e (65)",
                "nfce",
                "na recepção de eventos da UF, com cOrgao 92 onde a SVRS atende a UF",
            ),
        )
        for capacidade, codigo, tipo, nome, regras in (
            (
                "conciliação financeira",
                "110750",
                "tipo=conciliacao_financeira",
                "conciliação financeira",
                "1 a 100 pagamentos por evento e 1 a 99 eventos por nota; 657, 961, 437, 208, 577 e 579 conferidas antes "
                "do envio",
            ),
            (
                "cancelamento da conciliação financeira",
                "110751",
                "tipo=cancelamento_conciliacao",
                "cancelamento da conciliação financeira",
                "na sequência da conciliação cancelada; 459, 460, 573, 577 e 579 conferidas antes do envio",
            ),
        )
    ),
    *(
        _c(
            "NF-e (55)",
            capacidade,
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CERTIFICADO_A1,
            evidencia=evidencia,
            nota=(
                f"evento {codigo} da {norma} por POST /v2/nfe/documentos/{{referencia}}/eventos (tipo={tipo}); {destino}; "
                f"{regras}. Transporte falso; sem homologação"
            ),
            escopo=Escopo(operacao=f"evento {codigo} ({capacidade})"),
        )
        for capacidade, codigo, tipo, norma, destino, regras, evidencia in (
            (
                "insucesso na entrega",
                "110192",
                "insucesso_entrega",
                "NT 2023.005 v1.02",
                "sempre na SVRS, com cOrgao 92",
                "821 a 824, 577 e 579 conferidas antes do envio; 825 e 826 (cancelamento da nota) são do autorizador, e a "
                "simulação as repete; só o hash da imagem, sem coordenada em log ou trilha",
                "tests/test_contrato_v2_insucesso_entrega.py",
            ),
            (
                "cancelamento do insucesso na entrega",
                "110193",
                "cancelamento_insucesso",
                "NT 2023.005 v1.02",
                "sempre na SVRS, com cOrgao 92",
                "na sequência do insucesso cancelado; 459, 460, 573, 577 e 579 conferidas antes do envio",
                "tests/test_contrato_v2_insucesso_entrega.py",
            ),
            (
                "ator interessado (transportador)",
                "110150",
                "ator_interessado",
                "NT 2020.007 v1.10",
                "sempre no Ambiente Nacional, com cOrgao 91",
                "autor emitente (tpAutor 1), até 20 por nota; 323, 325, 421, 422, 423, 577 e 579 conferidas antes do envio",
                "tests/test_contrato_v2_ator_interessado.py",
            ),
            (
                "comprovante de entrega da NF-e",
                "110130",
                "comprovante_entrega",
                "NT 2021.001 v1.01",
                "sempre no Ambiente Nacional, com cOrgao 91",
                "821 a 824, 577 e 579 conferidas antes do envio; 825 e 826 (cancelamento da nota) são do autorizador, e a "
                "simulação as repete; só o hash da imagem, sem dado de quem recebeu em log ou trilha",
                "tests/test_contrato_v2_comprovante_entrega.py",
            ),
            (
                "cancelamento do comprovante de entrega da NF-e",
                "110131",
                "cancelamento_comprovante",
                "NT 2021.001 v1.01",
                "sempre no Ambiente Nacional, com cOrgao 91",
                "na sequência do comprovante cancelado; 459, 460, 573, 577 e 579 conferidas antes do envio",
                "tests/test_contrato_v2_comprovante_entrega.py",
            ),
            (
                "prorrogação do ICMS na remessa para industrialização",
                "111500 (1º prazo) ou 111501 (2º prazo)",
                "prorrogacao_1_prazo ou prorrogacao_2_prazo",
                "NT 2015.001 v1.30",
                "na recepção de eventos da UF, só em MG e SP, as que adotaram a NT",
                "item e quantidade da nota, pedido completo em MG, 222, 577 e 579 conferidos antes do envio; o deferimento é do "
                "Fisco (411500 e 411501), chega pela distribuição de DF-e e aparece em respostas_fisco; até 99 eventos por nota, com os "
                "cancelamentos",
                "tests/test_contrato_v2_prorrogacao.py",
            ),
            (
                "cancelamento da prorrogação do ICMS na remessa para industrialização",
                "111502 (1º prazo) ou 111503 (2º prazo)",
                "cancelamento_prorrogacao_1 ou cancelamento_prorrogacao_2",
                "NT 2015.001 v1.30",
                "na recepção de eventos da UF, só em MG e SP, as que adotaram a NT",
                "pelo Id e protocolo do pedido, em sequência própria; 640, 636, 222, 577 e 579 conferidas antes do envio; o "
                "deferimento é do Fisco (411502 e 411503) e aparece em respostas_fisco; um cancelamento por pedido (§7)",
                "tests/test_contrato_v2_prorrogacao.py",
            ),
        )
    ),
    _c(
        "NF-e (55)",
        "ator interessado (transportador)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        fonte="NT 2020.007 v1.10, P21 e regras 2P21-10, 2P21-14, P26-10 e P26-20",
        evidencia="tests/test_contrato_v2_ator_recebido.py",
        nota=(
            "evento 110150 em POST /v2/recebidos/{chave}/eventos, pelo destinatário (tpAutor 2) ou pelo transportador (tpAutor 3), "
            "sobre a nota que receberam; o autor sai da nota e do CNPJ que a recebeu; 323, 325, 421 a 423, 449, 574, 575, 577, "
            "579, 580, 594, 827 e 828 conferidas antes do envio; 371, 448 e 831 são do autorizador; HOMOLOGATED depende de "
            "credenciamento (D2)"
        ),
        escopo=Escopo(
            identidade="autor destinatário ou transportador",
            operacao="evento 110150 (ator interessado (transportador))",
        ),
    ),
    _c(
        "NF-e (55)",
        "inutilização",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfe_inutilizacao_rota.py",
        nota=(
            "rota com faixa única no banco, cUF pela tabela do IBGE e 102/256 tratados; "
            "HOMOLOGATED depende de credenciamento (D2). AC, BA e SP: eliminada em 11/11/2026 (NT 2023.002 v1.02), "
            "recusa local com a fonte em v1, v2 e MCP (tests/test_inutilizacao_encerrada.py)"
        ),
    ),
    _c(
        "NF-e (55)",
        "manifestação do destinatário",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia="tests/test_nfe_recebidos_integracao.py",
        nota=(
            "POST /v2/recebidos/{chave}/manifestacao nos 4 eventos (210200/210210/210220/210240): envEvento que "
            "sai validado no envConfRecebto_v1.00.xsd, assinatura conferida sem signxml contra o A1 de teste do "
            "tenant (byte adulterado e outro certificado invalidam), retEnvEvento do XSD, registro relido depois "
            "de descartar o pool e outro tenant 404; repetição, recusa e queda em tests/test_recebidos_rotas.py; "
            "até 2 de cada tipo (H02), intenção gravada antes da rede, 573 sem prova é situacao_incerta e só sai de novo com "
            "registrar_nova_sequencia "
            "(pendência externa MANIFESTACAO-573-SEM-PROVA) e o procEventoNFe sai por rota "
            "(tests/test_onb_manifestacao_pela_rota.py); "
            "e a rota v1 em tests/test_nfe_manifestacao_rota.py. Transporte falso; falta A1 ICP-Brasil para "
            "transmitir. Endpoint do AN (cOrgao 90) confirmado nas páginas oficiais de produção e de "
            "homologação (hom1.nfe.fazenda.gov.br); a rota usa a linha AN, não a UF da chave. Dois eventos de cada "
            "tipo, 10 dias da autorização para a ciência (o prazo das finais é do autorizador, 596) e justificativa só na não "
            "realizada (Ajuste SINIEF 07/05, cl. 15ª-C; NT 2020.001 v1.60): tests/test_onb_recebidos_pela_rota.py"
        ),
    ),
    _c(
        "NF-e (55)",
        "distribuição DF-e",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia="tests/test_nfe_recebidos_integracao.py",
        nota=(
            "POST /v2/recebidos/sincronizar com PostgreSQL real e retDistDFeInt do XSD 1.01: distNSU parte do "
            "ultNSU gravado (0 → 2 → 4) e não volta com o 137 zerado; queda no meio do lote não deixa nada e o "
            "mesmo pedido grava tudo; 137 grava a espera e 656 barra distNSU e consNSU sem tocar o transporte; o "
            "656 de um distNSU retoma do ultNSU dele e registra o intervalo pulado (NT 2014.002 §3.11.4.1); duas "
            "instâncias da aplicação ao mesmo tempo, a segunda esperando a vez (evento observado, sem relógio), "
            "sem NSU em dobro nem regresso. PENDENTE (lote do cursor único): com dois tenants no mesmo CNPJ a "
            "sequência de NSU é por tenant e um deles pode não receber nada pela distribuição. consChNFe e o "
            "docZip com teto em tests/test_nfe_dfe_servico.py. Namespace/SOAPAction por referências de terceiro "
            "corroboradas (D27-A aberto; WSDL oficial 403); transporte falso, sem AN real"
        ),
    ),
    _c(
        "NF-e (55)",
        "contingência",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_contingencia_nfe.py",
        nota=(
            "POST /v1/nfe/emitir: SVC-AN/SVC-RS (tpEmis 6/7) só com status 107 da SVC da UF (mapa oficial do "
            "portal), dhCont/xJust no XML e no DANFE, número novo, sem transmissão posterior (MOC 7.0 Anexo III "
            "§2.1.3 e §2.3.1); EPEC (tpEmis 4) com o evento 110140 no AN (136/573, §5.12.4), DANFE com a expressão "
            "do EPEC e o protocolo no campo 2 (Anexo II §3.9.3) e POST /v1/contingencia/{chave}/transmitir com a "
            "mesma chave em até 168 h (§3.3.8); fluxo indisponível → SVC → retorno → pendente inutilizada sem "
            "lacuna nem número repetido; XML no XSD 4.00; transporte falso. FS-DA (tpEmis 5, Anexo III §2.1.2): emissão "
            "sem transmitir, DANFE com a expressão e os 'Dados da NF-e' de 36 posições com o segundo código de barras "
            "(Anexo II §3.9.2), simplificado recusado (§3.11) e transmissão posterior com a mesma chave em até "
            "168 h (Ajuste SINIEF 07/05, cl. 11ª, § 7º; tests/test_contingencia_fsda.py). As três modalidades também pelo /v2, com "
            "estado em_contingencia, avisos de entrada e saída, regularização pela rota e pelo worker "
            "(tests/test_v2_contingencia_nfe.py, tests/test_v2_contingencia_worker.py). Fora: FS (tpEmis 2), só para o "
            "estoque de FS-IA do Convênio ICMS 58/95"
        ),
    ),
    _c(
        "NF-e (55)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_golden_representacoes.py",
        nota="golden do texto do DANFE A4 conferido contra o MOC 7.0 Anexo II: chave em 11 blocos, protocolo com data, colunas do item 3.1.7, FOLHA n/N com paginação (1 a 120 itens), fonte Times e corpos mínimos, marca SEM VALOR FISCAL; contingência SVC (dhCont/xJust) e EPEC (expressão e protocolo do evento no campo 2) em tests/test_contingencia_nfe.py; NT 2026.010 v1.10: bloco Total do IBS/CBS/IS (4.1) e total da nota pelo vNFTot (4.11) em tests/test_nfe_rtc_v161.py; fora: colunas opcionais (desconto, ICMS ST, IPI) suprimidas, contingência FS/FS-DA e o resto da NT 2026.010 (emitente, colunas IBS/CBS/IS por item, QR Code no modelo 55, valores comerciais transitórios)"
        + _NOTA_SITUACAO_IMPRESSA,
    ),
    _c(
        "NF-e (55)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_NFE,
        nota=(
            "POST /v1/nfe/emitir com transporte falso: NF-e gravada canonicamente igual à que saiu no envelope e "
            "procNFe igual ao devolvido, relidos depois de descartar o pool; outro tenant não lista nem alcança "
            "(404). A evidência antiga citava o teste da NFS-e"
        ),
    ),
    _c(
        "NF-e (55)",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia="tests/test_nfe_emitir_rota.py",
        nota="reserva atômica por tenant+CNPJ+modelo+série+ambiente chamada pela rota; dois clientes simultâneos em "
        "POST /v1/nfe/emitir recebem 1 e 2; sequência e número consumido sem confirmação em "
        "tests/test_nfe_emissao_servico.py",
    ),
)

_CELULAS_NFCE = (
    _c(
        "NFC-e (65)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia=_EVIDENCIA_INTEGRACAO_NFE,
        nota=(
            "POST /v1/nfce/gerar: mod=65 conferido campo a campo contra o pedido, número reservado na chave, "
            "QR Code v3 (?p=chave|3|tpAmb) e urlChave; sem transmissão. QR Code por registry UF -> versão e URL "
            "(app/nfe/qrcode_uf.py: v3 em todas as UF pela NT 2025.001 v1.03, v2 sem data de fim e recusado para "
            "pessoa física; URL oficial só de SP), v2 com o CSC lido do cofre e CSC_AUSENTE antes de numerar, "
            "hash e modelos conferidos contra os exemplos do Manual DANFE NFC-e v6.0 §4.3.6.1, §4.4.1 e §4.4.2 "
            "(tests/test_nfce_qrcode_registry.py, tests/test_nfce_qrcode_csc_rota.py); infRespTec também na "
            "off-line. URL do QR Code e urlChave das 27 UF pelo Portal Nacional da NFC-e "
            "(data/nfce_qrcode_uf.json, scripts.extrair_qrcode_nfce --check), com a vigência da página (GO, MG, PB, "
            "RJ, RN) e SP pela página da SEFAZ-SP (QR concorda; urlChave de produção diverge e vale a da SEFAZ-SP); "
            "preenchidas pelo motor quando o pedido não as traz e conferidas antes de numerar. AM e MA: linha da "
            "página não utilizável (sem esquema, espaço, parâmetro de exemplo), vale a URL do pedido. CFOP pela tabela "
            "do Portal v2.10, rejeição 770 (tests/test_cfop_emissao.py). Pelo /v2, os campos comuns do leiaute que a NFC-e admite "
            "(GTIN, unidade tributável, emit, dest, retTrib, infAdic, agropecuario, tpImp 4 e 5, cMunFGIBS com indPres 5), o "
            "CST 61 e o aviso do limite de R$ 200.000,00 (780) em tests/test_nfe_campos_comuns.py; a 704 não é conferida"
        ),
    ),
    *_celulas_emitente_cpf("NFC-e (65)", "NT 2023.002 v1.00 da NFC-e"),
    _celula_vinculacao_nfe("NFC-e (65)"),
    _c(
        "NFC-e (65)",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_NFE,
        nota=(
            "XML da rota validado no nfe_v4.00.xsd oficial carregado pelo teste; XML fora do leiaute recusado "
            "com REGRA_LEIAUTE, sem gravar e sem consumir número (tests/test_nfe_rotas_v1_leiaute.py); dia de "
            "transmissão sem pacote instalado recusado com LEIAUTE_INDISPONIVEL_NA_DATA (tests/test_leiaute_vigencia.py)"
        ),
    ),
    _c(
        "NFC-e (65)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_NFE,
        nota=(
            "DigestValue e SignatureValue recalculados sem signxml com a chave pública do A1 de teste do tenant; "
            "um byte adulterado ou outro certificado invalida"
        ),
    ),
    _c(
        "NFC-e (65)",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CERTIFICADO_A1,
        evidencia="tests/test_nfce_emitir_rota.py",
        nota="POST /v1/nfce/emitir usa endpoint modelo65 da tabela por UF/ambiente, escopo, cota, idempotência e transporte simulado; sem envio oficial",
    ),
    _c(
        "NFC-e (65)",
        "autorização síncrona",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CERTIFICADO_A1,
        evidencia="tests/test_nfce_emitir_rota.py",
        nota="protocolo sintético vinculado à chave modelo65 e persistido no serviço/API com transporte falso; o 120 (autorizada "
        "com alerta, NT 2026.002 v1.11 §2) autoriza e os alertas chegam ao cliente "
        "(tests/test_nfe_autorizada_com_alerta.py); sem homologação",
    ),
    _c(
        "NFC-e (65)",
        "autorização assíncrona",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CERTIFICADO_A1,
        evidencia="tests/test_nfce_consulta_recibo.py",
        nota=(
            "POST /v1/nfce/emitir aceita sincrono=false, monta indSinc=0 e persiste nRec para reconciliação; "
            "transporte permanece sintético e não há autorização oficial"
        ),
    ),
    _c(
        "NFC-e (65)",
        "consulta de recibo",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CERTIFICADO_A1,
        evidencia="tests/test_nfce_recibo_integracao.py",
        nota=(
            "POST /v1/nfe/recibos/{recibo}?uf=..&modelo=65: consReciNFe validado no XSD para o "
            "NFeRetAutorizacao do modelo 65 da tabela (não o do 55); 104 com protNFe 100 grava protocolo e "
            "procNFe (procNFe_v4.00.xsd, digVal igual ao DigestValue e assinatura conferida contra o A1 do "
            "tenant), relidos depois de descartar o pool; 105 não muda nada, 225 não vira autorização, "
            "resposta tardia não rebaixa a autorizada; sem modelo a rota segue a da NF-e e não toca a NFC-e, "
            "e outro tenant com o mesmo recibo não alcança a nota. A fila local com desfecho simulado "
            "continua em tests/test_nfce_consulta_recibo.py. Transporte falso; endpoints do modelo 65 da "
            "tabela por UF (fonte de terceiro, nfephp)"
        ),
    ),
    _c(
        "NFC-e (65)",
        "consulta por chave/situação",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia="tests/test_nfce_consulta.py",
        nota=(
            "GET/POST por chave usam consSitNFe/retConsSitNFe, endpoint modelo65 da tabela oficial, "
            "isolamento tenant/tipo e rejeição de protocolo de outra chave; transporte sintético, "
            "sem homologação ou transmissão real"
        ),
    ),
    _c(
        "NFC-e (65)",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CERTIFICADO_A1,
        evidencia="tests/test_contrato_v2.py",
        nota=(
            "transmitido pelo contrato v2 (POST /v2/nfce/documentos/{referencia}/eventos): evento 110111 "
            "assinado, envEvento validado no XSD oficial, retEvento com protocolo e procEventoNFe servido "
            "por rota (ONB-111). Contra SEFAZ simulada e dublê de transporte; sem homologação real. "
            "Endereço do evento do modelo 65 pela página oficial da NFC-e (SVRS) em AM, GO, MS, MT, PR, RS e SP, "
            "produção e homologação, e nunca o do 55 (tests/test_nfce_eventos_endpoints_rotas.py); as outras 20 UF "
            "seguem com a linha de terceiro (ACBr) até a relação UF -> autorizador da NFC-e entrar como fonte oficial. "
            "O cancelamento por substituição (110112) tem linha própria. "
            "POST /v1/nfce/{chave}/cancelamento transmite pelo mesmo registro de evento (prova, 573 com consulta, "
            "repetição sem rede, 409 se cancelada por 110112, trava de produção, outro tenant 404; "
            "tests/test_nfce_cancelamento_v1.py); 110111 e 110112 dividem a trava evento:{chave}:cancelamento "
            "(tests/test_evento_sequencia_corrida.py)"
        ),
    ),
    _c(
        "NFC-e (65)",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CERTIFICADO_A1,
        evidencia="tests/test_nfce_cancelamento_substituicao.py",
        nota=(
            "evento 110112 da NT 2018.004 por POST /v1/nfce/{chave}/cancelamento-substituicao e por "
            "POST /v2/nfce/documentos/{referencia}/eventos (tipo=cancelamento_substituicao, "
            "tests/test_contrato_v2_cancelamento_substituicao.py): regras da NT §2.7 conferidas antes de assinar "
            "(tpEmis 1 e 9, 168 h da autorização, emissão até 2 h, vNF, vICMS, destinatário e itens, substituta "
            "autorizada do mesmo tenant e emitente; tests/test_nfce_substituicao_regras.py), envelope no XSD "
            "genérico e no envEventoCancSubst_v1.00 do pacote oficial, endereço de evento do modelo 65, nota "
            "relida com trava depois da rede; sucesso, rejeição, queda, resposta atrasada (reconsulta), repetição "
            "e dois pedidos simultâneos; a nota vira cancelada, a substituta não muda, a fatura dela fecha e sai "
            "o webhook. Transporte falso; sem homologação"
        ),
        escopo=Escopo(operacao="cancelamento por substituição (110112)"),
    ),
    _c(
        "NFC-e (65)",
        "carta de correção",
        Implementacao.NOT_APPLICABLE,
        fonte="NFC-e não admite carta de correção; correção é por cancelamento",
    ),
    _c(
        "NFC-e (65)",
        "inutilização",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfce_inutilizacao_integracao.py",
        nota=(
            "POST /v1/nfe/inutilizacao com modelo 65: inutNFe no endpoint do modelo 65, validado no "
            "inutNFe_v4.00.xsd, mod=65, CNPJ do certificado e assinatura conferida contra o A1 do tenant; 102 "
            "grava protocolo e retInutNFe (XSD), relidos depois de descartar o pool; faixa por modelo e por "
            "tenant, repetida é 422 sem transmitir. Defeito corrigido: um 102 de outra faixa (modelo, série ou "
            "números) era gravado como prova; agora nada é gravado e a rota responde 504 retentável. "
            "Transporte falso; HOMOLOGATED depende de credenciamento (D2). AC, BA e SP: eliminada em 11/11/2026 "
            "(NT 2023.002 v1.02), recusa local com a fonte (tests/test_inutilizacao_encerrada.py)"
        ),
    ),
    _c(
        "NFC-e (65)",
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        fonte="NFC-e é documento de consumidor final; não há manifestação",
    ),
    _c(
        "NFC-e (65)",
        "distribuição DF-e",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        nota=(
            "pesquisa: o MOC 7.0 §5.7 e a NT 2014.002 v1.40 descrevem o NFeDistribuicaoDFe para os 'atores da "
            "NF-e', e o MOC avisa (§2, p. 16) que o acrônimo NF-e vale para os modelos 55 e 65; a única regra "
            "que separa o modelo é a H122 (618, 'modelo diferente de 55'), só no consChNFe. Nenhum trecho diz "
            "se o distNSU/consNSU entrega NFC-e, então nem N/A nem implementação. Falta: NT ou FAQ do Portal "
            "Nacional da NF-e que diga se o Ambiente Nacional distribui a NFC-e (modelo 65). A dependência "
            "antiga (CSC) não tinha relação com a distribuição"
        ),
    ),
    _c(
        "NFC-e (65)",
        "contingência",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_contingencia_nfce.py",
        nota=(
            "off-line (tpEmis 9) por POST /v1/nfce/emitir e /v1/nfce/gerar: número novo, dhCont/xJust "
            "obrigatórios, prazo até o fim do 1º dia útil seguinte (MOC 7.0 Anexo IV §2-§4); DANFE NFC-e com "
            "'EMITIDA EM CONTINGÊNCIA' e 2ª via 'Via do Estabelecimento'; POST /v1/contingencia/{chave}/transmitir "
            "com o mesmo XML e a mesma chave (rejeição, queda e SOAP Fault cobertos); a nº pendente de retorno é "
            "consultada e inutilizada (§5). Dia útil sem feriados (sem tabela oficial: antecipa o prazo). O EPEC da "
            "NFC-e (tpEmis 4) tem linha própria. Regularização pelo worker (app/contingencia/regularizacao_nfce.py): "
            "fila com reserva por prazo e SKIP LOCKED, nada travado durante a rede, espera crescente, consulta da "
            "chave antes de reenviar o que ficou sem desfecho, avisos contingencia.prazo_proximo (6 h antes, tests/test_avisos_proativos.py) e contingencia.prazo_vencido, trava de produção "
            "e escopo; dois workers com banco real sem dupla transmissão e worker que cai devolve o item "
            "(tests/test_nfce_regularizacao_worker.py); POST /v1/nfce/{chave}/regularizacao dá o mesmo passo do "
            "worker para a chave. Contrato do PDV em docs/integrations/pdv-nfce.md. Também pelo /v2 (tpEmis 9), com estado "
            "em_contingencia e avisos contingencia.entrou e contingencia.saiu (tests/test_v2_contingencia_nfe.py)"
        ),
    ),
    _c(
        "NFC-e (65)",
        "contingência",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        evidencia="tests/test_nfce_epec_sp.py",
        nota=(
            "só SP (NT 2016.002 v1.61; demais UFs recusadas com a regra B22-60, tests/test_nfce_epec_fora.py), pela "
            "NT 2014.003 v1.01 da SEFAZ-SP: POST /v1/nfce/emitir com tipo_emissao 4 gera a NFC-e (número novo, "
            "dhCont/xJust), monta o evento 110140 no eventoEPEC_v0.01.xsd oficial (assinado), registra no "
            "RecepcaoEPEC (sucesso só 136; 485 sem inventar protocolo; 142 com chNFePend), prazo de 24 h (MOC 7.0 "
            "Anexo I B09-50), bloqueio local de novo EPEC com EPEC vencido (§04.2), DANFE NFC-e com a frase da NT "
            "e o protocolo/motivo/hora (§03.1a D), regularização com a mesma chave por POST "
            "/v1/contingencia/{chave}/transmitir, dois pedidos sem reenvio; GET /v1/nfce/epec/servicos mostra os "
            "endereços e pendências. A transmissão real é recusada (501) até a fonte dar o que falta; os testes "
            "usam dublê da definição SOAP e transporte simulado"
        ),
        fonte=(
            "pendente: endereços do RecepcaoEPEC (homologação e produção) e do EPECStatusServico de produção "
            "terminam em '.asm' na página da SEFAZ-SP; namespace e action do Web Service (sem WSDL); se o "
            "nfeCabecMsg da NT 2014.003 §03.7 ainda é exigido; leiaute da consulta de status (NfeStatusServico2); "
            "prazo legal da SEFAZ-SP para o bloqueio (NT §04)"
        ),
        escopo=Escopo(operacao="EPEC (tpEmis 4)"),
    ),
    _c(
        "NFC-e (65)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_golden_representacoes.py",
        nota="golden do DANFE NFC-e conferido contra o manual 6.0: totais, consulta pela chave com a URL do XML, consumidor, protocolo com data, QR Code igual ao campo do XML, homologação e contingência off-line (tpEmis 9), com a 2ª via 'Via do Estabelecimento' em tests/test_contingencia_nfce.py; bobina de 80 mm (padrão) ou 58 mm (manual 6.0, itens 3.3 e 3.4; tests/test_cupom_modelo.py); fora: conferência de fonte (o manual não fixa)"
        + _NOTA_SITUACAO_IMPRESSA,
    ),
    _c(
        "NFC-e (65)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_NFE,
        nota=(
            "XML assinado gravado sem protocolo (rota local), relido depois de descartar o pool byte a byte igual "
            "à resposta; outro tenant recebe 404 na rota que lê o documento pela chave"
        ),
    ),
    _c(
        "NFC-e (65)",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia=_EVIDENCIA_INTEGRACAO_NFE,
        nota=(
            "reserva por tenant + CNPJ + modelo + série + ambiente; cinco POST /v1/nfce/gerar simultâneos, cada um com app, cliente "
            "e sessão próprios, recebem 1 a 5 sem repetir nem pular, e o contador termina em 6"
        ),
    ),
)

_NOTA_GERACAO_TRANSPORTE = "{rota}: XML conferido campo a campo contra o pedido, número reservado na chave; sem transmissão"
_NOTA_XSD_TRANSPORTE = (
    "XML da rota validado em {xsd} e o modal em {modal}, carregados pelo teste; os dois XSD também são "
    "aplicados em produção antes de devolver, gravar ou transmitir, e XML fora do leiaute é recusado com 422 "
    "REGRA_LEIAUTE sem gravar e sem consumir número (tests/test_transporte_leiaute_modal.py)"
)
_NOTA_ASSINATURA_TRANSPORTE = (
    "DigestValue e SignatureValue recalculados sem signxml com a chave pública do A1 de teste do tenant; "
    "um byte adulterado ou outro certificado invalida"
)
_NOTA_ARMAZENAMENTO_TRANSPORTE = (
    "XML assinado gravado sem protocolo (rota local), relido depois de descartar o pool byte a byte igual à "
    "resposta; a rota de evento acha o documento do tenant e devolve 404 a outro tenant, sem transmitir"
)
_NOTA_NUMERACAO_TRANSPORTE = (
    "reserva atômica por tenant+CNPJ+modelo+série+ambiente; cinco requisições simultâneas, cada uma com app, cliente e sessão "
    "próprios, recebem 1 a 5 sem repetir nem pular; chave composta quando a identidade é omitida"
)

#: Capacidades que o leiaute 4.00 não tem para o CT-e 57, com a fonte oficial; o teste citado em `evidencia`
#: lê os bytes oficiais (SHA-256 do manifesto) e confere cada frase citada.
_FONTE_SINCRONO_CTE = (
    "MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a: 'Eliminação do Serviço de Autorização Assíncrono') "
    "e §3.3 ('A forma de processamento das solicitações de serviços no CTe será síncrona'); a recepção do "
    "modelo 57 é o CTeRecepcaoSincV4, 'Processo: síncrono' (§4.2)"
)
_EVIDENCIA_NAO_APLICAVEL_CTE = "tests/test_cte_nao_aplicavel.py"

_EVIDENCIA_CONTEUDO_CTE = "tests/test_cte_conteudo.py"
_EVIDENCIA_EMISSAO_CTE = "tests/test_cte_emissao_integracao.py"
_NOTA_EMISSAO_CTE = (
    "emitido por POST /v1/transportes/cte/emitir com PostgreSQL real e transporte simulado que autoriza a chave "
    "enviada: XML enviado nos XSD do documento e do modal (com infRespTec), cteProc gravado no procCTe_v4.00.xsd, "
    "consulta por chave e DACTE (extração e PDF); recusa local com 422 sem gravar nem chamar a rede"
)
#: Uma célula por tipo de CT-e e por modal: a falta aparece na matriz em vez de sumir no agregado.
_CELULAS_CTE_TIPOS_E_MODAIS = (
    _c(
        "CT-e (57)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_EMISSAO_CTE,
        nota=(
            "tpCTe 0 com infCTeNorm completo do pedido, validado no XSD do documento e do modal; "
            + _NOTA_EMISSAO_CTE
        ),
        escopo=Escopo(operacao="tipo normal (tpCTe 0)"),
    ),
    _c(
        "CT-e (57)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_EMISSAO_CTE,
        nota=(
            "tpCTe 1: infCteComp com 1 a 10 chaves, sem infCTeNorm; regras 459, 849, 907, 269 e 517 locais; "
            "800 a 812, 267, 491, 655, 657 e 520 dependem do CT-e complementado no autorizador; "
            + _NOTA_EMISSAO_CTE
        ),
        escopo=Escopo(operacao="tipo complementar (tpCTe 1)"),
    ),
    _c(
        "CT-e (57)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_EMISSAO_CTE,
        nota=(
            "tpCTe 3: infCteSub (chCte, indAlteraToma) no infCTeNorm; regras 505, 503, 847 e 510 locais; "
            "568 a 571, 659, 739, 511 a 563, 834 e 738 a 742 dependem do CT-e substituído no autorizador; "
            + _NOTA_EMISSAO_CTE
        ),
        escopo=Escopo(operacao="tipo substituição (tpCTe 3)"),
    ),
    _c(
        "CT-e (57)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_ctesimp_rotas.py",
        nota=(
            "CT-e Simplificado (tpCTe 5 e 6, documento CTeSimp, NT CT-e 2024.002 v1.05 com NT 2026.004 §2, §6 e §8): "
            "POST /v1/transportes/cte-simplificado (gera) e /cte-simplificado/emitir (CTeRecepcaoSimpV4, "
            "cteSimpProc no procCTeSimp_v4.00.xsd); entregas em det com NF-e ou CT-e anteriores, IBS/CBS por item (CST, "
            "cClassTrib e alíquota pelas tabelas da SVRS, tests/test_rtc_documentos_cte_rotas.py) e "
            "IBSCBSTot pela soma; regras locais do grupo G com o código; SVC só tpCTe 5 (940), off-line, consulta, "
            "eventos e DACTE pelas rotas do CT-e; CFOP na relação do manual e vigente na data de emissão (676, "
            "tests/test_cfop_emissao.py); transporte falso. Ficam com o autorizador as regras de base e "
            "cadastro (lista em app/ctesimp/gerador.py)"
        ),
        escopo=Escopo(operacao="CT-e Simplificado (tpCTe 5/6)"),
    ),
    _c(
        "CT-e (57)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_EMISSAO_CTE,
        nota=(
            "rodo com RNTRC validado em cteModalRodoviario_v4.00.xsd; ordens de coleta (occ) não expostas; "
            + _NOTA_EMISSAO_CTE
        ),
        escopo=Escopo(operacao="modal rodoviário (01)"),
    ),
    *(
        _c(
            "CT-e (57)",
            "geração",
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            evidencia=_EVIDENCIA_EMISSAO_CTE,
            nota=(
                f"infModal/{tag} montado por app/cte/modais.py na ordem do XSD ({xsd}), validado nele e no do "
                f"documento (580); Anexo I item {item}; recusas locais: {regras}; DACTE com os dados do modal e "
                "golden (tests/test_cte_modais_golden.py); " + _NOTA_EMISSAO_CTE
            ),
            escopo=Escopo(operacao=f"modal {modal}"),
        )
        for modal, tag, xsd, item, regras in (
            (
                "aéreo (02)",
                "aereo",
                "cteModalAereo_v4.00.xsd",
                "3.2",
                "581 (vCarga); sem regra de negócio local além do XSD",
            ),
            (
                "aquaviário (03)",
                "aquav",
                "cteModalAquaviario_v4.00.xsd",
                "3.4",
                "581, 526 (containers só no redespacho intermediário e no vinculado, e obrigatórios neles)",
            ),
            (
                "ferroviário (04)",
                "ferrov",
                "cteModalFerroviario_v4.00.xsd",
                "3.3",
                "581, 582, 583, 584, 842; 709/710/711 (CT-e da ferrovia de origem) dependem do autorizador",
            ),
            (
                "dutoviário (05)",
                "duto",
                "cteModalDutoviario_v4.00.xsd",
                "3.5",
                "vCarga dispensado (581 só para os outros modais)",
            ),
            (
                "multimodal (06)",
                "multimodal",
                "cteMultiModal_v4.00.xsd",
                "3.6",
                "581; CNPJ da seguradora é obrigatório só no seguro do responsável pela contratação do "
                "transporte (Anexo I 3.6), o que o pedido não distingue: o XSD aceita o elemento vazio e a "
                "regra fica sem conferência local",
            ),
        )
    ),
)

_EVIDENCIA_EVENTOS_CTE = "tests/test_cte_eventos_prestacao.py"
_EVIDENCIA_ROTAS_EVENTOS_CTE = "tests/test_cte_eventos_prestacao_rotas.py"
_NOTA_EVENTO_COM_ROTA = (
    "{rota}: eventoCTe montado por app/cte/eventos_prestacao.py, assinado e validado em eventoCTe_v4.00.xsd e em "
    "{xsd}; registro comum (app/cte/evento_registro.py): intenção gravada antes do envio, procEventoCTe no XSD só "
    "com ambiente, chave, tipo e sequência conferidos, pedido repetido sem retransmitir, retomada depois de queda "
    "(504 com a tentativa pendente; 631 só vale para tentativa pendente nossa), SOAP Fault 502; recusas locais do "
    "MOC antes do envio ({regras}); protocolo do CT-e e CNPJ do emitente vêm do documento gravado; exige o escopo "
    "de emissão e a trava de produção; falta credenciamento para homologar (D2)"
)
_NOTA_DESACORDO = (
    "{rota}, e POST /v2/recebidos/{{chave}}/eventos com idempotencia, estado com prova e reconsulta "
    "(tests/test_onb_desacordo_pela_rota.py): evento do tomador sobre o CT-e recebido pela distribuição DF-e (documentos_recebidos; sem ele, "
    "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO), gravado em eventos_recebido (migration 0070); eventoCTe validado em "
    "eventoCTe_v4.00.xsd e em {xsd}; certificado do CNPJ base do tomador lido do XML (MOC CT-e 4.00 §6.5 e §6.6; "
    "pessoa física é pelo portal da SVRS e não passa por aqui); órgão receptor = SEFAZ autorizadora da UF da chave "
    "(§3.7.1 p. 28: 'SVRS' está na coluna do meio, 'SEFAZ Autoriz.' na do local, lidos por coordenadas); registro "
    "comum (intenção antes do envio, procEventoCTe no XSD, repetição sem reenviar, queda, 631, SOAP Fault); "
    "recusas locais antes do envio ({regras}); exige escopo de emissão e produção habilitada; falta credenciamento "
    "para homologar (D2)"
)
#: Uma célula por evento da prestação (item 6 do lote do conteúdo do CT-e).
_CELULAS_EVENTOS_CTE = (
    *tuple(
        _c(
            documento,
            "transmissão",
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CREDENCIAMENTO,
            evidencia=_EVIDENCIA_ROTAS_EVENTOS_CTE,
            nota=_NOTA_EVENTO_COM_ROTA.format(rota=rota, xsd=xsd, regras=regras),
            escopo=Escopo(operacao=f"evento {codigo} ({nome})"),
        )
        for documento, codigo, nome, rota, xsd, regras in (
            (
                "CT-e (57)",
                "110160",
                "registro do multimodal",
                "POST /v1/transportes/cte/{chave}/registro-multimodal",
                "evRegMultimodal_v4.00.xsd",
                "679 CT-e multimodal; sequência até 20 (636)",
            ),
            (
                "CT-e (57)",
                "110180",
                "comprovante de entrega",
                "POST /v1/transportes/cte/{chave}/comprovante-entrega",
                "evCECTe_v4.00.xsd",
                "636 até 999, 872, 873, 869, 870, 865, 871, 864, 860, 861",
            ),
            (
                "CT-e (57)",
                "110181",
                "cancelamento do comprovante",
                "POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar",
                "evCancCECTe_v4.00.xsd",
                "636 até 999, 866 protocolo de comprovante ativo",
            ),
            (
                "CT-e (57)",
                "110190",
                "insucesso na entrega",
                "POST /v1/transportes/cte/{chave}/insucesso-entrega",
                "evIECTe_v4.00.xsd",
                "636 até 999, 918, 919, 869, 920, 921, 922, 864, 923, 924, 926",
            ),
            (
                "CT-e (57)",
                "110191",
                "cancelamento do insucesso",
                "POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar",
                "evCancIECTe_v4.00.xsd",
                "636 até 999, 866 protocolo de insucesso ativo",
            ),
        )
    ),
    _c(
        "CT-e OS (67)",
        "transmissão",
        Implementacao.NOT_APPLICABLE,
        evidencia="tests/test_cte_eventos_prestacao_rotas.py",
        nota="a v1 e o /v2 respondem EVENTO_REVOGADO; a repetição do que foi registrado antes devolve o gravado",
        fonte="NT CT-e 2023.001 v1.03 §5 (p. 7): revoga o evento 110170 nas versões 3.00 e 4.00 e exige infGTVe (H045a, 927); "
        "produção em 26/06/2023 (p. 4)",
        escopo=Escopo(operacao="evento 110170 (informações da GTV)"),
    ),
    _c(
        "CT-e OS (67)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_onb_150_cteos_grupos.py",
        nota="revogada pela NT CT-e 2027.001 v1.00, p. 6, que cria a 1119 (um só CT-e complementado), ainda fora do motor. Interpretação, conferir em "
        "homologação: a NT CT-e 2026.005 v1.01 §10 (p. 12) diz CTe, sem o modelo; o motor recusa "
        "também no 67 o complementar do Simples com chaves de meses diferentes",
        escopo=Escopo(operacao="rejeição 909 no complementar"),
    ),
    _c(
        "MDF-e (58)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_onb_transportes_conteudo.py",
        nota="conferir em homologação: a F28 (MOC MDF-e 3.00b, Anexo I, p. 8) veda o mesmo CT-e duas vezes no MDF-e interestadual, e a "
        "NT MDF-e 2024.002 v1.01 não abre exceção para o CT-e Simplificado entregue em dois municípios",
        escopo=Escopo(operacao="rejeição 668 com CT-e Simplificado em dois municípios"),
    ),
    *tuple(
        _c(
            documento,
            "transmissão",
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CREDENCIAMENTO,
            evidencia="tests/test_cte_evento_tomador.py",
            nota=_NOTA_DESACORDO.format(rota=rota, xsd=xsd, regras=regras),
            escopo=Escopo(operacao=f"evento {codigo} ({nome})"),
        )
        for documento, rota_base in (
            ("CT-e (57)", "/v1/transportes/cte/{chave}/desacordo"),
            ("CT-e OS (67)", "/v1/transportes/cte-os/{chave}/desacordo"),
        )
        for codigo, nome, xsd, rota, regras in (
            (
                "610110",
                "prestação em desacordo",
                "evPrestDesacordo_v4.00.xsd",
                f"POST {rota_base}",
                "636 até 20, 787 (45 dias da autorização), 205, 218 e 755 (autor é o tomador)",
            ),
            (
                "610111",
                "cancelamento do desacordo",
                "evCancPrestDesacordo_v4.00.xsd",
                f"POST {rota_base}/cancelar",
                "636 até 20, 866 (protocolo de desacordo ativo), 218 e 755",
            ),
        )
    ),
    *tuple(
        _c(
            "MDF-e (58)",
            "transmissão",
            implementacao,
            validacao,
            dependencia,
            evidencia=evidencia,
            nota=nota,
            escopo=Escopo(operacao=f"evento {codigo} ({nome})"),
        )
        for codigo, nome, implementacao, validacao, dependencia, evidencia, nota in (
            (
                "110116",
                "pagamento da operação",
                Implementacao.IMPLEMENTED,
                Validacao.TESTED_INTEGRATION,
                Dependencia.CREDENCIAMENTO,
                "tests/test_mdfe_evento_rotas.py",
                "ONB-171, POST /v1/transportes/mdfe/{chave}/pagamento-operacao: autor é o emitente (MOC MDF-e 3.00b "
                "§6.5); eventoMDFe validado em eventoMDFe_v3.00.xsd e evPagtoOperMDFe_v3.00.xsd; nSeqEvento 1 (636); "
                "recusas locais 722 (modal rodoviário), 723 (proprietário TAC agregado) e K07 a K16 do infPag (724, "
                "727, 728, 729, 735 a 739, 746); intenção antes do envio, procEventoMDFe no XSD, repetição sem "
                "reenviar, 631, queda, SOAP Fault; exige escopo de emissão e produção habilitada; falta "
                "credenciamento para homologar (D2)",
            ),
            (
                "110117",
                "confirmação do serviço",
                Implementacao.IMPLEMENTED,
                Validacao.TESTED_INTEGRATION,
                Dependencia.CREDENCIAMENTO,
                "tests/test_mdfe_evento_rotas.py",
                "ONB-171, POST /v1/transportes/mdfe/{chave}/confirmacao-servico: autor é o contratante (MOC MDF-e "
                "3.00b §6.6) sobre o MDF-e recebido pela distribuição DF-e (eventos_recebido, migration 0070); "
                "evConfirmaServMDFe_v3.00.xsd; 636 (1 a 99), 747 (modal rodoviário), 748 (autor é um dos "
                "contratantes), 218 e 222; registro com prova, repetição, 631, queda e SOAP Fault; exige escopo de "
                "emissão e produção habilitada. O 110117 deste MOC é a confirmação, não a alteração do pagamento "
                "(essa é o 110118, abaixo)",
            ),
            (
                "110118",
                "alteração do pagamento do serviço",
                Implementacao.IMPLEMENTED,
                Validacao.TESTED_INTEGRATION,
                Dependencia.CREDENCIAMENTO,
                "tests/test_mdfe_evento_rotas.py",
                "ONB-171, POST /v1/transportes/mdfe/{chave}/alteracao-pagamento: autor é o emitente (MOC MDF-e "
                "3.00b §6.7, como o 110116, mas sem TAC agregado, sem infViagens e sem indAltoDesemp, e com a "
                "sequência de 1 a 99, K01/636); evAlteracaoPagtoServMDFe_v3.00.xsd; recusas locais 749 (modal "
                "rodoviário), 724/729 (prazo), 727, 728, 746 e 735 a 738 (e 739, regra F63 da emissão aplicada por analogia: não consta do §6.7.1); o MOC não exige o 110116 antes; o mesmo "
                "infPag repetido devolve o gravado, conteúdo novo sai na sequência seguinte; registro com prova, "
                "631, queda e SOAP Fault; exige escopo de emissão e produção habilitada; falta credenciamento "
                "para homologar (D2)",
            ),
        )
    ),
)

_CELULAS_CTE = (
    _c(
        "CT-e (57)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_TRANSPORTES,
        nota=(
            _NOTA_GERACAO_TRANSPORTE.format(rota="POST /v1/transportes/cte")
            + "; nenhum valor fiscal presumido (ADR-023): CFOP, natureza, tpServ, início/fim, retira, indIEToma, "
            "papéis (rem/exped/receb/dest/toma4), componentes, ICMS de todos os grupos do TImp com desoneração, "
            "ICMSUFFim, IBS/CBS (gIBSCBS, gTribRegular, gTribSN, estorno) e vTotDFe, carga com valor próprio, "
            "NF-e/outros/DC-e, docAnt, multimodal, observações e autXML vêm do pedido e são conferidos pelas "
            "regras locais do Anexo I 2.1, da NT 2025.001 v1.14b §5 e da NT 2026.005 SN v1.02 "
            "(tests/test_cte_conteudo.py); CST, cClassTrib, indicadores e alíquota do IBS/CBS pelas tabelas da SVRS na "
            "data de emissão, antes do certificado e do número (311 a 315, 388, 316/321/326, 366 a 369, 381 a 385, "
            "389/391/393, 319/324/328, 322, 330 a 332, 303/304, 1056/1057; tests/test_rtc_documentos_cte_rotas.py); "
            "pedido reduzido do contrato anterior recebe 422 com a lista do que "
            "informar; CFOP na relação do manual e vigente na data de emissão (676; app/tax/data/cfop.json, "
            "tests/test_cfop_emissao.py)"
        ),
    ),
    _c(
        "CT-e (57)",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_TRANSPORTES,
        nota=_NOTA_XSD_TRANSPORTE.format(xsd="cte_v4.00.xsd", modal="cteModalRodoviario_v4.00.xsd"),
    ),
    _c(
        "CT-e (57)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_TRANSPORTES,
        nota=_NOTA_ASSINATURA_TRANSPORTE,
    ),
    _c(
        "CT-e (57)",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_cte_transmissao.py",
        nota="POST /v1/transportes/cte/emitir: transporte falso; falta credenciamento para homologar (D2)",
    ),
    _c(
        "CT-e (57)",
        "autorização síncrona",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_cte_transmissao.py",
        nota="retCTe 100/103/105 e persistência de cteProc; sem protocolo não autoriza",
    ),
    _c(
        "CT-e (57)",
        "autorização assíncrona",
        Implementacao.NOT_APPLICABLE,
        evidencia=_EVIDENCIA_NAO_APLICAVEL_CTE,
        fonte=_FONTE_SINCRONO_CTE,
    ),
    _c(
        "CT-e (57)",
        "consulta de recibo",
        Implementacao.NOT_APPLICABLE,
        evidencia=_EVIDENCIA_NAO_APLICAVEL_CTE,
        fonte=_FONTE_SINCRONO_CTE
        + "; sem lote não há recibo, e o PL 4.00 (NT 2026.001 v1.01) não tem consReciCTe nem retConsReciCTe",
    ),
    _c(
        "CT-e (57)",
        "consulta por chave/situação",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_transportes_consulta_rota.py",
        nota="rota /v1/transportes/consulta usa resposta sintética, parser retConsSitCTe e reconciliação tenant/modelo/chave; sem SEFAZ real",
    ),
    _c(
        "CT-e (57)",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_cte_evento_rotas.py",
        nota=(
            "evento 110111 sempre com nSeqEvento=1 (MOC 4.00 §6.2.1 O01); registro 135/134/136 com "
            "procEventoCTe no XSD, duplicidade 631 (§5 N16); intenção gravada antes do envio e pedido "
            "repetido sem retransmitir; antes da rede, recusa o CT-e em MDF-e autorizado do tenant (Q15, 528) e "
            "com comprovante de entrega (Q16, 862), e avisa o prazo de 168 h (Ajuste SINIEF 09/2007, cl. 14ª; "
            "tests/test_cte_cancelamento_avisos.py); falta credenciamento para homologar (D2)"
        ),
    ),
    _c(
        "CT-e (57)",
        "carta de correção",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_cte_evento_rotas.py",
        nota=(
            "evento 110110 com xCondUso copiado do XSD, sequência 1 a 20 (§6.4.1 O01), igual à última "
            "registrada não retransmite; falta credenciamento para homologar (D2)"
        ),
    ),
    _c(
        "CT-e (57)",
        "inutilização",
        Implementacao.NOT_APPLICABLE,
        fonte=(
            "CT-e modelo 57, leiaute 4.00: MOC CT-e 4.00 (histórico: eliminação do serviço) "
            "e NT 2023.001 v1.03 (desativação); ver docs/cte-inutilizacao-4.00-bloqueio.md"
        ),
    ),
    _c(
        "CT-e (57)",
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        fonte="CT-e não tem manifestação do destinatário; tem desacordo e eventos próprios",
    ),
    _c(
        "CT-e (57)",
        "distribuição DF-e",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia="tests/test_recebidos_cte.py",
        nota=(
            "CTeDistribuicaoDFe (NT CT-e 2015.002 v1.00a): distNSU/consNSU com cUFAutor validados no XSD 1.00 "
            "do pacote PL_CTeDistDFe_100, retorno validado no retDistDFeInt_v1.00.xsd, controle de NSU por "
            "tenant/CNPJ/ambiente sem lacuna nem duplicata, retomada após falha no meio do lote, espera "
            "persistida (uma hora: 137 ou ultNSU=maxNSU, §2.5; 656 sem prazo na NT, piso operacional de uma "
            "hora) e concorrência; envelope de dois níveis inferido do NFeDistribuicaoDFe (WSDL não lido); "
            "transporte falso; sem SEFAZ nem AN real"
        ),
    ),
    _c(
        "CT-e (57)",
        "contingência",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia=_EVIDENCIA_CONTINGENCIA_CTE,
        nota=(
            "POST /v1/transportes/cte/emitir: off-line (tpEmis 2, NT CT-e 2026.004 v1.02 §6) com tpEmis na chave, "
            "dhCont/xJust no ide (G008/G009; dhCont depois do dhEmi recusado, G010), QR Code com sign RSA-SHA1 do "
            "certificado que assina (§9.2.2, G215/G217), XML no XSD 4.00, DACTE com o quadro da contingência e "
            "transmissão posterior com a mesma chave e o mesmo XML por POST /v1/contingencia/{chave}/transmitir "
            "(depois de 168 h a autorização sai fora de prazo, 150, e vale; 204 vai à consulta; protocolo só desta "
            "chave e tpAmb); SVC-RS/SVC-SP (tpEmis 7/8, §11.3.3) só na SVC da UF (mapa oficial do portal CT-e) e "
            "com status 113 (§4.6.5 M04), sem transmissão posterior; transporte falso. EPEC (4) e FS-DA (5) "
            "saíram com a NT 2026.004 (células por modalidade). DACTE do off-line: sem protocolo "
            "sai 'DACTE em Contingência - impresso em decorrência de problemas técnicos' (MOC §11.3.2, FS-DA, que a NT "
            "2026.004 §6 substitui pelo off-line nas regras G008/G009) e o quadro com o dhCont/xJust que o XML traz, "
            "titulado pelo tpEmis; pendente só a confirmação por um Anexo II (DACTE) atualizado. O documento do /v2 é "
            "regularizado pela rota do /v2 e pelo worker, e o 217 não o tira de em_contingencia "
            "(tests/test_contrato_v2_transportes.py)"
        ),
    ),
    _c(
        "CT-e (57)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_golden_representacoes.py",
        nota="golden do DACTE montado pelo gerador de produção (tests/golden_documentos.py, cte_dacte) e conferido contra o anexo II do MOC 4.00: chave, protocolo com data, tomador com IE, endereço e indicador, quantidades, RNTRC, outros documentos, documentos anteriores, desoneração, partilha com a UF de término, IBS/CBS, vTotDFe e observações (tests/test_cte_conteudo.py), tomador toma3/toma4, ICMS por variante, tipo do CT-e, listas de chaves com paginação e marca de homologação; QR Code só sai se o XML trouxer infCTeSupl/qrCodCTe; em contingência off-line, sem protocolo, o DACTE sai com 'DACTE em Contingência - impresso em decorrência de problemas técnicos' (MOC CT-e 4.00 §11.3.2, FS-DA; a NT 2026.004 v1.02 §6, G008/G009 e H004/H005, troca FS-DA por OffLine) sem 'SEM VALOR FISCAL', e o quadro do dhCont/xJust que o XML traz, titulado pelo tpEmis lido do XML; pendente só a confirmação por um Anexo II atualizado em tests/test_contingencia_cte.py; fora: quadros dos modais não rodoviários"
        + _NOTA_SITUACAO_IMPRESSA,
    ),
    _c(
        "CT-e (57)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_TRANSPORTES,
        nota=_NOTA_ARMAZENAMENTO_TRANSPORTE,
    ),
    _c(
        "CT-e (57)",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia=_EVIDENCIA_INTEGRACAO_TRANSPORTES,
        nota=_NOTA_NUMERACAO_TRANSPORTE
        + ". A evidência antiga (tests/test_transporte_emissao_rota.py) só tinha reserva sequencial",
    ),
)

#: Modalidades que o MOC CT-e 4.00 (fev/2023) lista e o leiaute vigente não tem, ou que existem sem fonte aqui.
_XSD_TPEMIS_CTE = (
    "XSD vigente src/notasbr/schemas/cte-4.00/cteTiposBasico_v4.00.xsd (pacote das NT 2026.004/2026.005): "
    "ide/tpEmis do {tipo} só aceita {valores}"
)
_NT_2026_004 = (
    "NT CT-e 2026.004 v1.02 §6 (sources/oficiais/cte-nt-2026-004-2026-12-14/CTe-NT-2026.004-v1.02.pdf, produção "
    "14/12/2026)"
)
_CELULAS_CONTINGENCIA_CTE = (
    _c(
        "CT-e (57)",
        "contingência",
        Implementacao.NOT_APPLICABLE,
        evidencia="tests/test_contingencia_regras.py",
        fonte=(
            f"{_NT_2026_004}: 'O tipo de emissão (tpEmis) deixa de aceitar o valor 5'; "
            + _XSD_TPEMIS_CTE.format(tipo="TCTe", valores="1, 2, 3, 4, 7 e 8 (sem o 5)")
        ),
        escopo=Escopo(operacao="FS-DA (tpEmis 5)"),
    ),
    _c(
        "CT-e (57)",
        "contingência",
        Implementacao.NOT_APPLICABLE,
        evidencia="tests/test_contingencia_regras.py",
        fonte=(
            f"{_NT_2026_004}: 'O evento EPEC deixa de ser aceito pelo ambiente de autorização' (110113 recusado com "
            "629); o CT-e tpEmis 4 segue recepcionado só para conciliar EPEC já registrado, e este motor não "
            "registrou EPEC de CT-e antes da NT"
        ),
        escopo=Escopo(operacao="EPEC (tpEmis 4)"),
    ),
    _c(
        "CT-e (57)",
        "contingência",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia=_EVIDENCIA_CONTINGENCIA_CTE,
        nota=(
            f"{_NT_2026_004}: off-line por POST /v1/transportes/cte/emitir com tipo_emissao 2 e contingencia; "
            "transmissão posterior com a mesma chave e o mesmo XML; fora de prazo depois de 168 h (150) aceito"
        ),
        escopo=Escopo(operacao="off-line (tpEmis 2)"),
    ),
    _c(
        "CT-e OS (67)",
        "contingência",
        Implementacao.NOT_APPLICABLE,
        evidencia="tests/test_contingencia_regras.py",
        fonte=(
            "MOC CT-e 4.00 §11.2 d) ('Aplicável ao modelo 57') e §11.3.4 ('EPEC \N{EN DASH} Evento Prévio de Emissão em "
            "Contingência (Apenas modelo 57)'); "
            + _XSD_TPEMIS_CTE.format(tipo="TCTeOS", valores="1, 2, 7 e 8 (sem o 4)")
        ),
        escopo=Escopo(operacao="EPEC (tpEmis 4)"),
    ),
    _c(
        "CT-e OS (67)",
        "contingência",
        Implementacao.NOT_APPLICABLE,
        evidencia="tests/test_contingencia_regras.py",
        fonte=(
            f"{_NT_2026_004}: 'O tipo de emissão (tpEmis) deixa de aceitar o valor 5' (CTe, CTeOS e CTe Simplificado); "
            + _XSD_TPEMIS_CTE.format(tipo="TCTeOS", valores="1, 2, 7 e 8 (sem o 5)")
        ),
        escopo=Escopo(operacao="FS-DA (tpEmis 5)"),
    ),
    _c(
        "CT-e OS (67)",
        "contingência",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia=_EVIDENCIA_CONTINGENCIA_CTE,
        nota=(
            f"{_NT_2026_004}: off-line por POST /v1/transportes/cte-os/emitir com tipo_emissao 2 e contingencia "
            "(H004/H005, H131/H133); transmissão posterior pelo CTeRecepcaoOSV4 com a mesma chave e o mesmo XML"
        ),
        escopo=Escopo(operacao="off-line (tpEmis 2)"),
    ),
)

#: Serviços que o MDF-e não tem; o teste citado em `evidencia` lê os bytes oficiais (SHA-256 do manifesto) e
#: confere cada frase citada.
_FONTE_ASSINCRONO_MDFE = (
    "NT MDF-e 2024.001 v1.02, 'Desativação do Serviço Assíncrono' (p. 5): 'Data de Desativação dos Serviços "
    "MDFeRecepcao e MDFeRetornoRecepcao: 30/06/2024'; o MOC MDF-e 3.00b §3.1 e §3.3 só documenta a recepção "
    "síncrona (MDFeRecepcaoSinc), a única que a página de serviços da SVRS publica"
)
_EVIDENCIA_NAO_APLICAVEL_MDFE = "tests/test_mdfe_nao_aplicavel.py"

_CELULAS_MDFE = (
    _c(
        "MDF-e (58)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_mdfe_documento.py",
        nota=_NOTA_GERACAO_TRANSPORTE.format(rota="POST /v1/transportes/mdfe")
        + " (tests/test_integracao_transportes.py); tpEmit do pedido (1 prestador com infCTe, 2 carga própria e 3 "
        "CT-e globalizado com infNFe), tpTransp, infPercurso, seg e prodPred com infLotacao, qCTe/qNFe contados, "
        "XML aceito pelo XSD do documento e do modal pela rota e pela emissão com transporte falso "
        "(tests/test_mdfe_documento.py); regras do MOC 3.00b F14 a F20, F26, F51, F54, F55, F91 a F94, NT "
        "2024.001 F89c, NT 2025.001 F55a/F55b e NT 2026.001 (CIOT, 684) recusadas com REGRA_LEIAUTE antes de "
        "montar; modal rodoviário do pedido (modal_rodoviario, obrigatório) na ordem do XSD com as regras F52 a "
        "F66, F89, F95 a F104 e F108 (tests/test_mdfe_modal_rodoviario.py, tests/test_mdfe_rodoviario.py); "
        "qrCodMDFe (F114) da página oficial da SVRS. Fora: chaves de CT-e/NF-e conferidas só no formato (F30, F37 "
        "e duplicidade F28/F29 não), município e UF (F08 a F13) e percurso pelas divisas (F90)",
    ),
    _c(
        "MDF-e (58)",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_mdfe_modal_rodoviario.py",
        nota=_NOTA_XSD_TRANSPORTE.format(
            xsd="mdfe_v3.00.xsd", modal="mdfeModalRodoviario_v3.00.xsd"
        )
        + "; XSD do pacote PL_MDFe_300b NT 2025.001 1.04, byte a byte do ZIP oficial "
        "(tests/test_transporte_pacotes_oficiais.py), com a data de implantação dele pendente de fonte; no MDF-e, XML da geração e o entregue ao transporte na emissão aceitos pelos dois XSD, e modal "
        "fora do XSD recusado em /mdfe e /mdfe/emitir sem gravar, sem transmitir e sem consumir número",
    ),
    _c(
        "MDF-e (58)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_TRANSPORTES,
        nota=_NOTA_ASSINATURA_TRANSPORTE
        + ". Prova o mecanismo (infMDFe assinado, digest e chave conferem) sobre o MDF-e com o modal mínimo "
        "do XSD preenchido e aceito pelo XSD do modal",
    ),
    _c(
        "MDF-e (58)",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_mdfe_transmissao.py",
        nota=(
            "POST /v1/transportes/mdfe/emitir com transporte falso; endpoints das 27 UFs pela página oficial da "
            "SVRS. O XML entregue ao transporte traz o modal do pedido aceito pelo XSD oficial do modal, e o "
            "fora do leiaute não é transmitido (tests/test_mdfe_modal_rodoviario.py); timeout é 504 com SEM_CONF "
            "gravado, SOAP Fault é 502 AUTORIZADOR_RECUSOU sem gravar; sem SEFAZ real"
        ),
    ),
    _c(
        "MDF-e (58)",
        "autorização síncrona",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_mdfe_transmissao.py",
        nota=(
            "retMDFe 100/103/105 e persistência de mdfeProc; sem protocolo não autoriza. O mdfeProc gravado "
            "contém o MDF-e com o modal aceito pelo XSD do modal (tests/test_mdfe_modal_rodoviario.py); "
            "retorno sintético, sem SEFAZ real"
        ),
    ),
    _c(
        "MDF-e (58)",
        "autorização assíncrona",
        Implementacao.NOT_APPLICABLE,
        evidencia=_EVIDENCIA_NAO_APLICAVEL_MDFE,
        fonte=_FONTE_ASSINCRONO_MDFE,
    ),
    _c(
        "MDF-e (58)",
        "consulta de recibo",
        Implementacao.NOT_APPLICABLE,
        evidencia=_EVIDENCIA_NAO_APLICAVEL_MDFE,
        fonte=_FONTE_ASSINCRONO_MDFE
        + "; o recibo só existia no lote assíncrono (MDFeRetornoRecepcao, desativado na mesma data)",
    ),
    _c(
        "MDF-e (58)",
        "consulta por chave/situação",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_transportes_consulta_rota.py",
        nota=(
            "rota /v1/transportes/consulta usa resposta sintética, parser retConsSitMDFe e reconciliação "
            "tenant/modelo/chave, com MDFeConsulta da página oficial da SVRS; não encerrados (MDFeConsNaoEnc) "
            "em /v1/transportes/mdfe/nao-encerrados e /v2/mdfe/nao-encerrados, validado no XSD; sem SEFAZ real. Mantido: consSitMDFe e "
            "retConsSitMDFe têm leiaute próprio, que não contém o modal do documento consultado"
        ),
    ),
    _c(
        "MDF-e (58)",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_mdfe_evento_rotas.py",
        nota=(
            "evento 110111 por rota, validado em evCancMDFe/eventoMDFe/retEventoMDFe/procEventoMDFe 3.00 com "
            "retorno sintético de registro e de rejeição; a mesma rota-base registra encerramento (110112, "
            "com estado encerrado_em), inclusão de condutor (110114) e de DF-e (110115); MDF-e encerrado "
            "recusa novos eventos sem chamar o autorizador (609); SOAP Fault nos quatro eventos é 502 "
            "AUTORIZADOR_RECUSOU com a tentativa sem aceite; sem SEFAZ real. Mantido: o evento é validado "
            "nos XSD de evento, que não contêm o modal; o MDF-e de origem do teste sai da rota com o modal "
            "mínimo do XSD"
        ),
    ),
    _c(
        "MDF-e (58)",
        "carta de correção",
        Implementacao.NOT_APPLICABLE,
        fonte="MDF-e não tem CC-e; tem encerramento e cancelamento",
    ),
    _c(
        "MDF-e (58)",
        "inutilização",
        Implementacao.NOT_APPLICABLE,
        evidencia=_EVIDENCIA_NAO_APLICAVEL_MDFE,
        fonte=(
            "Ajuste SINIEF 21/2010, cláusula décima quarta: o Pedido de Inutilização de Número do MDF-e é a "
            "'Redação original, efeitos até 30.11.12'; desde 01.12.12 a cláusula trata do encerramento. O MOC "
            "MDF-e 3.00b §3.1 (Modelo Conceitual) lista os serviços sem inutilização, o PL 3.00b não tem "
            "inutMDFe e a página de serviços da SVRS não o publica"
        ),
    ),
    _c(
        "MDF-e (58)",
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        fonte="MDF-e não tem manifestação do destinatário",
    ),
    _c(
        "MDF-e (58)",
        "distribuição DF-e",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia="tests/test_mdfe_dfe.py",
        nota=(
            "MDFeDistribuicaoDFe (NT 2015.002): distNSU/consNSU validados no XSD 1.00, controle de NSU por "
            "tenant/CNPJ/ambiente sem lacuna nem duplicata, retomada após falha no meio do lote e espera "
            "persistida (uma hora, 678); 137 com ultNSU menor que o pedido grava a espera sem voltar o NSU, a "
            "lacuna conta do primeiro NSU entregue (regra 3 do /v2) e SOAP Fault é 502 AUTORIZADOR_RECUSOU; "
            "transporte falso; sem SEFAZ real"
        ),
    ),
    _c(
        "MDF-e (58)",
        "contingência",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_contingencia_mdfe.py",
        nota=(
            "off-line (tpEmis 2) por POST /v1/transportes/mdfe/emitir: tpEmis na chave e no ide, QR Code com sign "
            "RSA-SHA1 da chave pelo certificado que assina (MOC 3.00b §9.2.2, §11.1-§11.2), XML no XSD 3.00, "
            "DAMDFE com 'EMISSÃO EM CONTINGÊNCIA' no lugar do protocolo (Anexo II §2.4) e transmissão posterior "
            "com a mesma chave em até 168 h por POST /v1/contingencia/{chave}/transmitir; transporte falso. O documento do /v2 é "
            "regularizado pela rota do /v2 e pelo worker, e o 217 não o tira de em_contingencia "
            "(tests/test_contrato_v2_transportes.py)"
        ),
    ),
    _c(
        "MDF-e (58)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_golden_representacoes.py",
        nota="golden do DAMDFE conferido campo a campo contra a figura 2.7.1 do anexo II do MOC 3.00b: chave, protocolo com data, emitente com CEP e RNTRC, modal (ide/modal), veículos de tração e reboques com placa e RNTRC, condutores (CPF e nome), vale-pedágio (responsável, fornecedor, comprovante), listas de chaves com paginação e marca de homologação; QR Code só sai se o XML trouxer infMDFeSupl/qrCodMDFe; seguro e produto predominante não constam da figura e não são impressos; fora: modais aéreo, aquaviário e ferroviário. O XML do golden é montado em tests/golden_documentos.py; o DAMDFE do XML do gerador (tests/test_damdfe.py) e pela rota /v1/representacoes a partir do mdfeProc que a emissão grava imprime placa, RNTRC e condutores (tests/test_mdfe_modal_rodoviario.py)"
        + _NOTA_SITUACAO_IMPRESSA,
    ),
    _c(
        "MDF-e (58)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia=_EVIDENCIA_INTEGRACAO_TRANSPORTES,
        nota=_NOTA_ARMAZENAMENTO_TRANSPORTE
        + ". Prova a guarda fiel e isolada do que foi gerado: o MDF-e com o modal aceito pelo XSD do modal",
    ),
    _c(
        "MDF-e (58)",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia=_EVIDENCIA_INTEGRACAO_TRANSPORTES,
        nota=_NOTA_NUMERACAO_TRANSPORTE
        + ". A evidência antiga (tests/test_transporte_emissao_rota.py) só tinha reserva sequencial",
    ),
)

#: NFCom (modelo 62), E17.1: rota real `/v1/nfcom` e `/v2/nfcom/documentos`, PostgreSQL real e transporte falso.
_EVIDENCIA_NFCOM = "tests/test_nfcom_rotas_v1.py"
_EVIDENCIA_NFCOM_V2 = "tests/test_nfcom_v2.py"
_EVIDENCIA_NFCOM_FONTES = "tests/test_nfcom_fontes.py"
_NOTA_UFS_NFCOM = (
    "; endpoints e QR Code só de MG, MS, MT e RS (página oficial de serviços): para as outras 23 UFs não há fonte "
    "oficial de qual autorizador as atende (sources/manifest.yaml, nao_encontrado), e a emissão recusa"
)
_FONTE_SERVICOS_NFCOM = (
    "MOC NFCom 1.00a, Visão Geral, §3.1: o autorizador oferece só recepção síncrona de uma nota, consulta da "
    "situação, status do serviço e registro de eventos"
)
_FONTE_EVENTOS_NFCOM = (
    "MOC NFCom 1.00a, Visão Geral, §3.6.1: do emitente só o cancelamento (110111; a NT 2026.001 v1.01 acrescenta "
    "110300/110301, linha própria); os demais são do fisco"
)


def _nfcom(
    capacidade: str,
    implementacao: Implementacao = Implementacao.IMPLEMENTED,
    validacao: Validacao = Validacao.TESTED_INTEGRATION,
    dependencia: Dependencia = Dependencia.NONE,
    *,
    evidencia: str = _EVIDENCIA_NFCOM,
    nota: str = "",
    fonte: str = "",
) -> Celula:
    return _c(
        "NFCom (62)", capacidade, implementacao, validacao, dependencia, evidencia, nota, fonte
    )


_CELULAS_NFCOM = (
    _nfcom(
        "geração",
        nota=(
            "POST /v1/nfcom e /v2/nfcom/documentos: XML conferido campo a campo contra o pedido (tags do leiaute + "
            "sufixo de unidade, ONB-011/012), chave do MOC §2.1.3 (cNF de 7, nSiteAutoriz 0), xMun do IBGE, totais "
            "somados com o sinal do cClass (§7.7) e do indDevolucao e conferidos (TOTAL_DIVERGENTE), base x alíquota NBR 5891 "
            "(TRIBUTO_INCONSISTENTE) e regras G20-G36a, G78, G84, G86, G105a/b do Anexo I antes de montar; CFOP vigente "
            "na data de emissão (433, tests/test_cfop_emissao.py); tabelas da "
            "SVRS por app.rtc (app/tax/data/tabelas_rtc_svrs.json): cClass da NFCom (G83, G87, G88, G89; cofaturamento "
            "409 pela G100, sem CNPJLD) e CST/cClassTrib vigentes, compatíveis e permitidos na NFCom (NT 2025.001 RTC "
            "v1.14a, regras 002, 003, 004 e 004-a), alíquotas do IBS/CBS por ano e ambiente (316, 321, 326; NT 2026.004 §3) "
            "(tests/test_nfcom_pedido.py, tests/test_nfcom_gerador.py); gRed (cClassTrib 200043 e 200044, 60 %) e "
            "gDevTrib por ente, gIBSCBS exigido pelo CST no CRT 3 (006), gEstornoCred e doação pelos indicadores da tabela, com os totais, no XML do /v2 "
            "(tests/test_nfcom_ibscbs.py); DV do CNPJ do destinatário (G22, tests/test_dfe_servicos_cnpj_destinatario.py); CNPJ com letras da emissão ao cancelamento, no QR Code "
            "e no DANFE-COM, recusado antes de 06/04/2026 em homologação e de 06/07/2026 em produção (NT Conjunta 2025.001 "
            "p. 4; NT NFCom 2026.001 v1.01 p. 6 e 8; tests/test_nfcom_cnpj_alfa.py). Fora: tpFat 1/2, "
            "ICMSUFDest, retTrib, gCompraGov, ISUFEmit e gDif (nenhum cClassTrib da NFCom o permite). gTribSN e "
            "tpRegimeIBSCBS do Simples, com os totais (NT 2026.005 v1.02, 1090, 1091, 1100 a 1106 e 1110 a 1112; "
            "tests/test_simples_gtribsn.py)" + _NOTA_UFS_NFCOM
        ),
    ),
    _nfcom(
        "validação XSD",
        nota=(
            "XML da rota validado no nfcom_v1.00.xsd (PL_NFCOM_1.00 NT 2026.005 RTC SN 1.01, bytes do pacote "
            "oficial) carregado pelo teste; o XSD também roda em produção antes de gravar, e fora do leiaute é 422 "
            "REGRA_LEIAUTE sem gravar e sem consumir número; nfcomProc, procEventoNFCom e consSitNFCom no XSD"
        ),
    ),
    _nfcom(
        "assinatura",
        nota=(
            "infNFCom assinado (RSA-SHA1, C14N, MOC §3.2.4); DigestValue e SignatureValue recalculados sem signxml "
            "com a chave do A1 de teste; um byte adulterado invalida; CNPJ-base do certificado = emitente (E03)"
        ),
    ),
    _nfcom(
        "transmissão",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/nfcom/emitir e /v2/nfcom/documentos: SOAP 1.2 com NFComDadosMsg em GZip + Base64 (MOC "
            "§3.4.1) para a URL do catálogo; Idempotency-Key obrigatória na v1 (mesma chave, mesmo documento; outro corpo, 409; "
            "tests/test_dfe_servicos_idempotencia.py), com a cota de emissão da NF-e e do /v2 (429 e 503; a repetição não gasta); duplicidade (204/539) é situação incerta na v1, no v2 e na contingência, e "
            "número guardado no autorizador (218, 224, 101, 102, duplicidade) não volta (tests/test_dfe_servicos_numero_guardado.py); documento gravado antes do envio; timeout fica sem confirmação (504, "
            "`cstat` nulo e `sem_confirmacao`; o rótulo interno nunca sai como cStat), SOAP Fault "
            "502 AUTORIZADOR_RECUSOU, circuito aberto não envia; produção desligada por padrão (modelo nfcom "
            "habilitado no tenant e escopo producao); resposta atrasada relê o documento e o registro do /v2 com "
            "trava e não troca a autorização ou o cancelamento gravados por outra requisição "
            "(tests/test_nfcom_corrida.py); transporte falso, sem SVRS real" + _NOTA_UFS_NFCOM
        ),
    ),
    _nfcom(
        "autorização síncrona",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "retNFCom 100/150 só autoriza com protNFCom desta chave e deste tpAmb, nProt de 16 dígitos (§7.4) e "
            "nfcomProc válido no XSD; "
            "rejeição, 100 sem protocolo, nProt de 15 e protNFCom fora do leiaute não autorizam; /v2 ONB-031 "
            "(tests/test_nfcom_v2.py); retorno sintético"
        ),
    ),
    _nfcom(
        "autorização assíncrona",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFCOM_FONTES,
        fonte=_FONTE_SERVICOS_NFCOM + " e §4.2 ('síncrona sem a formação de lotes')",
    ),
    _nfcom(
        "consulta de recibo",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFCOM_FONTES,
        fonte=_FONTE_SERVICOS_NFCOM + "; sem lote não há recibo",
    ),
    _nfcom(
        "consulta por chave/situação",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/nfcom/{chave}/consultar e /v2 reconsultar: consSitNFCom no XSD, retConsSitNFCom completa a "
            "prova de NFCom sem confirmação; o 101 sozinho NÃO marca o cancelamento: só o procEventoNFCom do 110111 "
            "(sequência 1, vinculado 135, com chave, tipo, sequência e ambiente desta nota no pedido e no retorno) o "
            "prova (cria o registro se o cancelamento foi feito por outro meio); sem ele a nota fica `situacao_incerta` "
            "(v1) / `estado: situacao_incerta` (v2), não vale como autorizada e o cancelamento novo é recusado até a "
            "reconsulta trazer o evento (tests/test_nfcom_cancelamento_prova.py); "
            "217 depois da emissão vira erro_envio no /v2, salvo autorização gravada durante a consulta; eventos do "
            "fisco lidos do procEventoNFCom (tests/test_nfcom_soap.py, tests/test_nfcom_corrida.py); rejeição com "
            "a orientação do catálogo do Anexo I da NFCom; retorno incompleto (protNFCom sem infProt) não autoriza "
            "nem derruba; consulta v1 exige escopo de transmissão e grava trilha; status do serviço em GET "
            "/v1/nfcom/status-servico (NFComStatusServico, §4.4; tests/test_nfcom_contraprova.py); eventos de marcação do "
            "Fisco (240140, 240150/240151, 240160 a 240162, 240170; §3.6.2, ONB-191) gravados só com prova desta "
            "chave e ambiente e vinculados (135; o 136 não vincula, §5.1.7), lidos também na reconsulta da autorizada pelo /v2 (GET .../eventos-fisco): 240140 marca "
            "a NFCom substituída e ajuste/cofaturamento ativos recusam o cancelamento aqui (L06, L08, L09; "
            "tests/test_nfcom_eventos_fisco.py); retorno sintético"
        ),
    ),
    _nfcom(
        "cancelamento",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "evento 110111 sequência 1 (§6.1, L02) no eventoNFCom/evCancNFCom; 135 grava procEventoNFCom válido e cancela, "
            "134/136 registram sem cancelar (§5.1.7), 631 não é aceite: a consulta traz o procEventoNFCom vinculado "
            "desta chave e ambiente ou o estado fica incerto (a repetição consulta, não reenvia), rejeição permite nova "
            "tentativa, pedido concorrente (ou a consulta) não troca a prova, retorno de outra chave/tipo/sequência/ambiente "
            "ou sem chave, tipo ou sequência não é prova (fica pendente e a consulta fecha); NFCom de substituição "
            "(finNFCom 3) não se cancela (L07, 524); intenção gravada antes do envio e reenviada igual; outra justificativa é 409; /v2 "
            "ONB-040/041/052 (tests/test_nfcom_v2.py, tests/test_nfcom_cancelamento_repeticao.py)"
        ),
    ),
    _nfcom(
        "substituição e ajuste",
        dependencia=Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfcom_substituicao_ajuste.py",
        nota=(
            "finNFCom 3 (gSub com chNFCom ou gNF, motSub 01 a 06 pela NT 2026.002) e 4 (chNFComAnt/nItemAnt em cada "
            "item), /v1 e /v2, idempotência e DANFE-COM com a referência. Conferidas aqui: G43 a G47, G53, G58, G59, "
            "G64, G80 e L07; G65 vale pelo XSD (tpFat 0 é o faturamento normal; o texto da regra diz 1) e só o "
            "tpFat 0 é emitido. Ficam com o autorizador, que conhece a nota anterior: G48 a G52, G54, G55, G60 a "
            "G63, G66, G56 e G57 (esta facultativa da UF). Pendência de interpretação: G78 (ajuste normal exige "
            "gFat) contradiz G80 (ajuste não leva gFat); vale a G80 (ADR 0019)"
        ),
    ),
    _nfcom(
        "evento de tributação do Simples Nacional",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFCOM_FONTES,
        fonte=(
            "NT NFCom 2026.005 v1.01 §8 e §9: o evento 412140 (Tributação do Simples Nacional) e o 412141 "
            "(Cancelamento da Tributação) têm 'Autor do Evento: Administração Tributária'; o emitente não os registra"
        ),
    ),
    _nfcom(
        "carta de correção",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFCOM_FONTES,
        fonte=_FONTE_EVENTOS_NFCOM,
    ),
    _nfcom(
        "inutilização",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFCOM_FONTES,
        fonte=_FONTE_SERVICOS_NFCOM + "; não há serviço de inutilização",
    ),
    _nfcom(
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFCOM_FONTES,
        fonte=_FONTE_EVENTOS_NFCOM + "; não há evento do destinatário",
    ),
    _nfcom(
        "distribuição DF-e",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFCOM_FONTES,
        fonte=_FONTE_SERVICOS_NFCOM + "; não há serviço de distribuição de DF-e",
    ),
    _nfcom(
        "contingência",
        dependencia=Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_contingencia_nfcom.py",
        nota=(
            "off-line (tpEmis 2, MOC §11 e §11.1) por POST /v1/nfcom/emitir com tipo_emissao 2: tpEmis na chave e no "
            "ide, dhCont/xJust só no off-line (G04/G05) e dhCont até a emissão (G06), QR Code com sign RSA-SHA1 da "
            "chave pelo certificado que assina (§9.2.2; G146-G148) conferido com a chave pública, XML no XSD, nada "
            "transmitido; linha de contingência com o prazo do fim do primeiro dia útil seguinte (§11.1); "
            "transmissão posterior com a mesma chave e o mesmo XML por POST /v1/contingencia/{chave}/transmitir "
            "(150 fora de prazo é autorização, G38; 204 e 100 sem protocolo desta chave/ambiente/16 dígitos ficam "
            "sem_confirmacao com a consulta como próxima ação; resposta atrasada relida com trava não troca a "
            "autorização gravada pela consulta); DANFE-COM com 'EMITIDO EM CONTINGÊNCIA' e 'Pendente de "
            "autorização' no lugar do protocolo, sem dhCont/xJust (Anexo II §2.1.3); transporte falso. Também pelo /v2 (tpEmis 2), com estado em_contingencia, avisos de entrada e "
            "saída, regularização pela rota e pelo worker "
            "(tests/test_v2_contingencia_servicos.py, tests/test_v2_contingencia_worker.py)"
        ),
    ),
    _nfcom(
        "representação (PDF)",
        evidencia="tests/test_danfecom.py",
        nota=(
            "DANFE-COM pelo MOC NFCom Anexo II v1.00, divisões I a VII (posições não reguladas), golden do texto e "
            "conteúdo conferido divisão a divisão: sinal negativo de cClass de dedução, '(Devolução)', protocolo "
            "com data, chave em 11 blocos, QR Code do XML, marca de homologação e de sem protocolo; GET "
            "/v1/nfcom/{chave}/danfecom e /v2 pdf (ONB-051)" + _NOTA_SITUACAO_IMPRESSA
        ),
    ),
    _nfcom(
        "armazenamento",
        nota=(
            "XML assinado e nfcomProc gravados, relidos depois de descartar o pool byte a byte iguais à resposta, "
            "com ETag/X-Sha256; outro tenant recebe 404"
        ),
    ),
    _nfcom(
        "numeração",
        nota=(
            "reserva atômica por tenant + CNPJ emitente + modelo + série + ambiente (tabela numeracao_identidade, "
            "migration 0049); cinco requisições simultâneas, cada uma com app e sessão próprios, recebem 1 a 5; "
            "erro de leiaute devolve o número; /v2 reaproveita o número da rejeitada (ONB-022)"
        ),
    ),
    _c(
        "NFCom (62)",
        "vinculação de pagamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        "tests/test_nfcom_vinculacao.py",
        "eventos do emitente (o emissor do DFe, com o certificado do CNPJ-base) 110300 Vinculação do Pagamento e "
        "110301 Cancelamento da vinculação (NT NFCom 2026.001 v1.01 §3 e §4), pelo núcleo comum com a NFAg e a "
        "NFGás (POST /v1/nfcom/{chave}/vincular-pagamento e /cancelar-vinculacao e /v2/nfcom/documentos/{ref}/"
        "eventos; tests/test_dfe_servicos_vinculacao.py): evVincPgto/evCancVincPgto no XSD oficial (os do pacote corrigido da NT são os bytes do "
        "versionado), sequência 1 a 999 por tipo (L02/Q02), nPag 1 a 990, CNPJ do recebedor conferido (L11, 1001), "
        "prova só do retorno deste evento, nenhuma trava durante a rede, idempotência, queda reenvia o mesmo evento, 631 só vira registro com o evento "
        "assinado aqui listado pela consulta, cancelamento pelo protocolo da vinculação (Q05). Vale a partir de "
        "06/04/2026 em homologação e 04/05/2026 em produção (cronograma da NT, p. 3), conferido pela data do "
        "dhEvento; o split payment que dá uso aos campos está previsto para 2027 (NT p. 3). Códigos de "
        "tpMeioPgto: conferidos pela autoridade (L12, 1003), a tabela é do IT DFe ainda não publicado. O grupo "
        "pgtoVinc da própria NFCom (NT §2) não é montado",
        escopo=Escopo(operacao="110300 e 110301", vigencia="hom. 2026-04-06; prod. 2026-05-04"),
    ),
)


#: NFAg (modelo 75): rota real `/v1/nfag` e `/v2/nfag/documentos` pelo núcleo comum, PostgreSQL real e transporte
#: falso. Fontes: MOC NFAg 1.00l (Visão Geral, Anexo I, Anexo II v1.02), NT 2026.004 v1.02, NT 2026.001 v1.01 e o PL
#: NT2026.004 RTC 1.02 (ADR 0035).
_EVIDENCIA_NFAG = "tests/test_nfag_rotas_v1.py"
_EVIDENCIA_NFAG_FONTES = "tests/test_nfag_fontes.py"
_FONTE_SERVICOS_NFAG = (
    "MOC NFAg 1.00l, Visão Geral, §3.1: o autorizador oferece recepção síncrona de uma nota, consulta da situação, "
    "status do serviço e registro de eventos"
)
_FONTE_EVENTOS_NFAG = (
    "MOC NFAg 1.00l, Visão Geral, §3.6.1 (Relação dos Tipos de Evento): do emitente só o cancelamento (110111); "
    "a NT 2026.001 v1.01 acrescenta a vinculação de pagamento (110300/110301); os demais são do fisco"
)


def _nfag(
    capacidade: str,
    implementacao: Implementacao = Implementacao.IMPLEMENTED,
    validacao: Validacao = Validacao.TESTED_INTEGRATION,
    dependencia: Dependencia = Dependencia.NONE,
    *,
    evidencia: str = _EVIDENCIA_NFAG,
    nota: str = "",
    fonte: str = "",
    escopo: Escopo | None = None,
) -> Celula:
    return _c(
        "NFAg (75)",
        capacidade,
        implementacao,
        validacao,
        dependencia,
        evidencia,
        nota,
        fonte,
        escopo,
    )


_CELULAS_NFAG = (
    _nfag(
        "geração",
        nota=(
            "POST /v1/nfag e /v2/nfag/documentos: XML conferido campo a campo contra o pedido (tags do leiaute + "
            "sufixo de unidade), chave do MOC §2.1.3 (Id 'NFAG' + chave, cNF de 7, site 0), ligacao, gMed, gTarif, "
            "gMedicao, IBSCBS obrigatório (NT 2026.002) completo pelo módulo comum app.rtc: gDif, gDevTrib e gRed por "
            "ente, gALCZFMCBS, gTribRegular, gTribCompraGov, gTribSN e gEstornoCred, cClassTrib na tabela vigente e CST "
            "compatível, alíquota do ano (G81, G91, G103 e NT 2026.004 §3), contas G84-G119 e NT 2026.002 §3-§5 "
            "(1015, 1021, 1022, 1024, 1040-1045, 1055); tabelas da SVRS (app/tax/data/tabelas_rtc_svrs.json, "
            "scripts/extrair_tabelas_rtc.py --check): indicadores do CST e do cClassTrib por data de emissão (G75, G78, "
            "G79, G83, G85-G87, G93, G95-G97, G105, G107-G109, G113-G115, G139, G143, 1056, 1057) e do cClass "
            "(G69, G71-G73, NT 2026.004 §8 regras 06-08, 1022, 1028, 1029); CRT do emitente (315) com o autorizador; "
            "finNFAg 3 com gSub (G37-G39, G44; DANFAG com a substituída), tpFat 2 a 5 (infPAA G54/G55, "
            "gFatConjunto G58-G60 e G66, NT 2026.004 §8 regras 01-03 e 09-13), gProcRef com gIBSCBS (NT 2026.004 §6); "
            "gCompraGov (G82/G92/G104, G136-G138, rejeições 1004-1008 e 1012; 1009-1011, 1013 e 1014 "
            "com o autorizador); PIS, COFINS, retTrib (G172-G175, vNF = vProd - retenções pela G177), "
            "indDevolucao (G47, G48, G53), TFS, TFU, gFat, gAgencia com gHistCons, "
            "gQualiAgua, autXML; totais com o sinal do cClass (§7.6), NBR 5891 nos tributos e regras G18-G26, G67, "
            "G70, G102, G167-G171 e NT 2026.004 (1050, 1054, 1068) antes de montar; vTotDFe = vNF em 2026. Fora: "
            "nenhum grupo com fonte recusado (tpPagAnt 3 com gPagAntecipado e 820008, NT 2026.002 §6; pgtoVinc, NT "
            "2026.001 §2; gRespTec sem CSRT, futura NT); SVRS para as 27 UFs (ADR 0035)"
        ),
    ),
    _nfag(
        "validação XSD",
        nota=(
            "XML da rota validado no nfag_v1.00.xsd do PL NT2026.004 RTC 1.02 (bytes do pacote oficial) carregado "
            "pelo teste; o XSD também roda antes de gravar, e fora do leiaute é 422 REGRA_LEIAUTE sem consumir "
            "número; nfagProc, procEventoNFAg, consSitNFAg, consStatServNFAg, evVincPgto e evCancVincPgto no XSD"
        ),
    ),
    _nfag(
        "assinatura",
        nota=(
            "infNFAg assinado (RSA-SHA1, C14N, MOC §3.2.4); DigestValue e SignatureValue recalculados sem signxml; "
            "um byte adulterado invalida; CNPJ-base do certificado = emitente (rejeição 213)"
        ),
    ),
    _nfag(
        "transmissão",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/nfag/emitir e /v2/nfag/documentos: SOAP 1.2 com nfagDadosMsg em GZip + Base64 (MOC §3.4.1) "
            "para a URL da página oficial da SVRS; Idempotency-Key obrigatória na v1 (mesma chave, mesmo documento; outro corpo, 409; "
            "tests/test_dfe_servicos_idempotencia.py), com a cota de emissão da NF-e e do /v2 (429 e 503; a repetição não gasta); duplicidade (204/539) é situação incerta na v1, no v2 e na contingência, e "
            "número guardado no autorizador (218, 224, 101, 102, duplicidade) não volta (tests/test_dfe_servicos_numero_guardado.py); documento gravado antes do envio; timeout sem confirmação (504, "
            "`cstat` nulo), SOAP Fault 502, circuito aberto não envia; produção desligada por padrão; resposta "
            "atrasada relida com trava (núcleo comum, provado também pela NFCom); dado do consumidor fora de log, "
            "métrica e mensagem de erro; transporte falso, sem SVRS real"
        ),
    ),
    _nfag(
        "autorização síncrona",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "retNFAg 100/150 só autoriza com protNFAg desta chave e deste tpAmb, nProt de 16 dígitos (§7.4) e "
            "nfagProc válido no XSD; rejeição, nProt de 15, outra chave e outro ambiente não autorizam; /v2 ONB-031 "
            "(tests/test_nfag_v2.py); retorno sintético"
        ),
    ),
    _nfag(
        "autorização assíncrona",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFAG_FONTES,
        fonte=_FONTE_SERVICOS_NFAG + " e §4.2 (modelo síncrono, uma nota)",
    ),
    _nfag(
        "consulta de recibo",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFAG_FONTES,
        fonte=_FONTE_SERVICOS_NFAG + "; sem lote não há recibo",
    ),
    _nfag(
        "consulta por chave/situação",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/nfag/{chave}/consultar e /v2 reconsultar: consSitNFAg no XSD, completa a prova sem "
            "confirmação; o 101 sozinho não marca o cancelamento (só o procEventoNFAg do 110111 vinculado desta chave "
            "e ambiente, no pedido e no retorno; sem ele `situacao_incerta`); eventos de marcação do Fisco "
            "(240140, 240160 a 240162, 240170; MOC §3.6.1) gravados só com prova, com 240140 marcando a nota "
            "substituída e L06/L09 recusando o cancelamento, também em GET /v2/nfag/documentos/{ref}/eventos-fisco "
            "(tests/test_dfe_servicos_fisco.py); retorno incompleto não autoriza; consulta v1 exige escopo de "
            "transmissão e grava trilha (tests/test_dfe_servicos_prova.py); "
            "217 depois da emissão vira erro_envio no /v2; status do serviço por GET /v1/nfag/status-servico e "
            "/v2/nfag/status-servico (consStatServNFAg, 107/108/109, §4.4); retorno sintético"
        ),
    ),
    _nfag(
        "cancelamento",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "evento 110111 sequência 1 (§6.1, L02) no eventoNFAg/evCancNFAg; 135 grava procEventoNFAg válido e "
            "cancela; 631 não é aceite (a repetição consulta, nunca reenvia; só o procEvento vinculado prova); repetição reenvia o mesmo evento assinado e outra justificativa é 409; L06/L07/L09 recusados sem ir à rede "
            "(tests/test_dfe_servicos_prova.py; L07 com a substituta emitida de verdade pela v1 e pela v2, finNF* 3 e gSub, "
            "tests/test_dfe_servicos_fisco.py); repetição não reenvia; intenção gravada antes do envio; /v2 ONB-040/041/052, inclusive o "
            "cancelamento pedido pela v2 de nota já cancelada pela v1 (tests/test_nfag_v2.py)"
        ),
    ),
    _nfag(
        "cancelamento",
        dependencia=Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfag_vinculacao.py",
        nota=(
            "NT 2026.001 v1.01 §3 e §4: 110300 (evVincPgto, um pgto, CNPJ do recebedor conferido, L11/1001) e "
            "110301 (evCancVincPgto, só de vinculação registrada, Q05), sequência 1 a 999, vigência pelo "
            "cronograma (homologação 06/04/2026, produção 04/05/2026), intenção reaproveitada na repetição, prova "
            "pela consulta; POST /v1/nfag/{chave}/vincular-pagamento e /cancelar-vinculacao e /v2 eventos "
            "vinculacao_pagamento e cancelamento_vinculacao"
        ),
        escopo=Escopo(operacao="vinculação de pagamento (110300) e cancelamento dela (110301)"),
    ),
    _nfag(
        "carta de correção",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFAG_FONTES,
        fonte=_FONTE_EVENTOS_NFAG,
    ),
    _nfag(
        "inutilização",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFAG_FONTES,
        fonte=_FONTE_SERVICOS_NFAG + "; não há serviço de inutilização",
    ),
    _nfag(
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFAG_FONTES,
        fonte=_FONTE_EVENTOS_NFAG + "; não há evento do destinatário",
    ),
    _nfag(
        "distribuição DF-e",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFAG_FONTES,
        fonte=_FONTE_SERVICOS_NFAG + "; não há serviço de distribuição de DF-e",
    ),
    _nfag(
        "contingência",
        dependencia=Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_contingencia_nfag.py",
        nota=(
            "off-line (tpEmis 2, MOC §11 e §11.1) por POST /v1/nfag/emitir com tipo_emissao 2: tpEmis na chave e no "
            "ide, dhCont/xJust, QR Code com sign RSA-SHA1 da chave conferido com a chave pública, nada transmitido, "
            "prazo do fim do primeiro dia útil seguinte; transmissão posterior com a mesma chave por POST "
            "/v1/contingencia/{chave}/transmitir (autorização sem prova fica sem_confirmacao); DANFAG com "
            "'EMITIDA EM CONTINGÊNCIA' e sem o protocolo (Anexo II §2.4); transporte falso. Também pelo /v2 (tpEmis 2), com estado em_contingencia, avisos de entrada e "
            "saída, regularização pela rota e pelo worker "
            "(tests/test_v2_contingencia_servicos.py, tests/test_v2_contingencia_worker.py)"
        ),
    ),
    _nfag(
        "representação (PDF)",
        evidencia="tests/test_danfag.py",
        nota=(
            "DANFAG pelo MOC NFAg Anexo II v1.02 (posições não reguladas): emitente, destinatário e ligação, "
            "identificação com chave em 11 blocos e protocolo, itens com IBS estadual, municipal e CBS e sinal de "
            "dedução, tributos e taxas, leituras, histórico de consumo, qualidade da água, informações "
            "complementares e de pagamento, QR Code do XML, marca de homologação e de sem protocolo; GET "
            "/v1/nfag/{chave}/danfag e /v2 pdf" + _NOTA_SITUACAO_IMPRESSA
        ),
    ),
    _nfag(
        "armazenamento",
        nota=(
            "XML assinado e nfagProc gravados e devolvidos byte a byte, com ETag/X-Sha256 no /v2; outro tenant "
            "recebe 404 (tests/test_seguranca_bola.py)"
        ),
    ),
    _nfag(
        "numeração",
        nota=(
            "reserva atômica por tenant + CNPJ emitente + modelo + série + ambiente (numeracao_identidade, CHECK "
            "ampliado na migration 0053); cinco requisições simultâneas, cada uma com app e sessão próprios, recebem "
            "1 a 5; erro de leiaute devolve o número; /v2 reaproveita o número da rejeitada (ONB-022)"
        ),
    ),
)

#: NFGás (modelo 76): rota real `/v1/nfgas` e `/v2/nfgas/documentos` pelo núcleo comum, PostgreSQL real e transporte
#: falso. Fontes: MOC NFGas 1.00g (Visão Geral, Anexo I, Anexo II v1.00a), NT 2026.004 v1.02, NT 2026.001 v1.01 e o
#: PL NT2026.004 RTC 1.02 (ADR 0035).
_EVIDENCIA_NFGAS = "tests/test_nfgas_rotas_v1.py"
_EVIDENCIA_NFGAS_FONTES = "tests/test_nfgas_fontes.py"
_FONTE_SERVICOS_NFGAS = (
    "MOC NFGas 1.00g, Visão Geral, §3.1: o autorizador oferece recepção síncrona de uma nota, consulta da situação, "
    "status do serviço e registro de eventos"
)
_FONTE_EVENTOS_NFGAS = (
    "MOC NFGas 1.00g, Visão Geral, §3.6.1 (Relação dos Tipos de Evento): do emitente só o cancelamento (110111); "
    "a NT 2026.001 v1.01 acrescenta a vinculação de pagamento (110300/110301); os demais são do fisco"
)


def _nfgas(
    capacidade: str,
    implementacao: Implementacao = Implementacao.IMPLEMENTED,
    validacao: Validacao = Validacao.TESTED_INTEGRATION,
    dependencia: Dependencia = Dependencia.NONE,
    *,
    evidencia: str = _EVIDENCIA_NFGAS,
    nota: str = "",
    fonte: str = "",
    escopo: Escopo | None = None,
) -> Celula:
    return _c(
        "NFGás (76)",
        capacidade,
        implementacao,
        validacao,
        dependencia,
        evidencia,
        nota,
        fonte,
        escopo,
    )


_CELULAS_NFGAS = (
    _nfgas(
        "geração",
        nota=(
            "POST /v1/nfgas e /v2/nfgas/documentos: XML conferido campo a campo contra o pedido (tags do leiaute + "
            "sufixo de unidade), chave do MOC §2.1.3 (Id 'NFGas' + chave, cNF de 7, site 0), instalacao, gMed, "
            "det/gNormal com gTarif e prod (gMedicao, CFOP, fatores PCS/PTZ/P/T, vItemLiq/vProdLiq), ICMS00, "
            "10, 20, 40/41, 51, 60, 70, 90, gICMSPrevistoPagtoAntecip (tpPagAnt 1 ou 2, NT 2026.004 pp. 5-6) ou "
            "indSemCST (vICMS = vBC x pICMS pela G61/G62, p. 11; 51, 60 e ST só pela estrutura do XSD), IBSCBS "
            "obrigatório (NT 2026.002) completo pelo módulo comum app.rtc: gDif, gDevTrib e gRed por ente, "
            "gALCZFMCBS, gTribRegular, gTribCompraGov e gEstornoCred, cClassTrib na tabela vigente e CST compatível, "
            "alíquota do ano (G74, G85, G97 e NT 2026.004 §3), contas G75-G118 e NT 2026.002 §6-§8 (1015, 1021, 1022, "
            "1024, 1040-1045, 1055); tabelas da SVRS (app/tax/data/tabelas_rtc_svrs.json, "
            "scripts/extrair_tabelas_rtc.py --check): indicadores do CST e do cClassTrib por data de emissão (G68, G71, "
            "G72, G77, G79-G81, G88, G90-G92, G100, G102-G104, G108-G110, 303, 304, 1056, 1057) e do cClass (G57, G59, "
            "G60, 1022, 1028, 1029); CRT do emitente (315) com o autorizador; ICMS previsto (1051-1053) desde 01/02/2027 "
            "em homologação e 01/03/2027 em produção; "
            "gCompraGov (G76/G87/G99, rejeições 398-400, 1004-1008 e 1012; 1009-1011, 1013 e 1014 com o autorizador; "
            "ICMS previsto também com tpOperGov 4); "
            "finNFGas 3 com gSub (G36-G38, G43; DANFGas com a substituída), tpFat 2 e 3 (G46-G50, G166-G170; agregadora com "
            "gAgregadora), "
            "PIS, COFINS, retTrib (G140-G147, vNF = vProd - retenções pela G150, mais o ICMS ST pela NT 2027.001 §6), indDevolucao (G48, G56; sinal pela "
            "p. 23), gVolContrat e gProcRef (só estrutura: o Anexo não tem regra G de cálculo), TxReg, total com ICMSTot (vBCST, vST e vFCPST somados dos "
            "itens), gFat, gAgencia com gHistCons, "
            "autXML; totais com o sinal do cClass (§7.6), NBR 5891 nos tributos e regras G19-G25, G58, G66-G67, "
            "G84, G94, G96, G107, G125-G150, G167 e G169 antes de montar; CFOP na relação do manual e vigente na data de "
            "emissão (433, tests/test_cfop_emissao.py); vTotDFe = vNF em 2026. Fora: "
            "nenhum grupo com fonte recusado (tpPagAnt 3 com gPagAntecipado e 820008, NT 2026.002 §9; pgtoVinc, NT "
            "2026.001 §2; gRespTec sem CSRT, futura NT); SVRS para as "
            "27 UFs (ADR 0035); códigos das rejeições G125 a G138 lidos por coordenadas na linha da regra (p. 21 do Anexo I)"
        ),
    ),
    _nfgas(
        "validação XSD",
        nota=(
            "XML da rota validado no nfgas_v1.00.xsd do PL NT2026.004 RTC 1.02 (bytes do pacote oficial) carregado "
            "pelo teste; o XSD também roda antes de gravar, e fora do leiaute é 422 REGRA_LEIAUTE sem consumir "
            "número; nfgasProc, procEventoNFGas, consSitNFGas, consStatServNFGas, evVincPgto e evCancVincPgto no XSD"
        ),
    ),
    _nfgas(
        "assinatura",
        nota=(
            "infNFGas assinado (RSA-SHA1, C14N, MOC §3.2.4); DigestValue e SignatureValue recalculados sem "
            "signxml; um byte adulterado invalida; CNPJ-base do certificado = emitente (rejeição 213)"
        ),
    ),
    _nfgas(
        "transmissão",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/nfgas/emitir e /v2/nfgas/documentos: SOAP 1.2 com nfgasDadosMsg em GZip + Base64 (MOC "
            "§3.4.1) para a URL da página oficial da SVRS; Idempotency-Key obrigatória na v1 (mesma chave, mesmo documento; outro corpo, 409; "
            "tests/test_dfe_servicos_idempotencia.py), com a cota de emissão da NF-e e do /v2 (429 e 503; a repetição não gasta); duplicidade (204/539) é situação incerta na v1, no v2 e na contingência, e "
            "número guardado no autorizador (218, 224, 101, 102, duplicidade) não volta (tests/test_dfe_servicos_numero_guardado.py); documento gravado antes do envio; timeout sem "
            "confirmação (504, `cstat` nulo), SOAP Fault 502, circuito aberto não envia; produção desligada por "
            "padrão; resposta atrasada relida com trava (núcleo comum, tests/test_nfgas_corrida.py); dado do "
            "consumidor fora de log, métrica e mensagem de erro; transporte falso, sem SVRS real"
        ),
    ),
    _nfgas(
        "autorização síncrona",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "retNFGas 100/150 só autoriza com protNFGas desta chave e deste tpAmb, nProt de 16 dígitos (§7.4) e "
            "nfgasProc válido no XSD; rejeição, nProt de 15, outra chave e outro ambiente não autorizam; /v2 "
            "ONB-031 (tests/test_nfgas_v2.py); retorno sintético"
        ),
    ),
    _nfgas(
        "autorização assíncrona",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFGAS_FONTES,
        fonte=_FONTE_SERVICOS_NFGAS + " e §4.2 (modelo síncrono, uma nota)",
    ),
    _nfgas(
        "consulta de recibo",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFGAS_FONTES,
        fonte=_FONTE_SERVICOS_NFGAS + "; sem lote não há recibo",
    ),
    _nfgas(
        "consulta por chave/situação",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/nfgas/{chave}/consultar e /v2 reconsultar: consSitNFGas no XSD, completa a prova sem "
            "confirmação; o 101 sozinho não marca o cancelamento (só o procEventoNFGas do 110111 vinculado desta chave "
            "e ambiente, no pedido e no retorno; sem ele `situacao_incerta`); eventos de marcação do Fisco "
            "(240140, 240160 a 240162, 240170; MOC §3.6.1) gravados só com prova, com 240140 marcando a nota "
            "substituída e L06/L09 recusando o cancelamento, também em GET /v2/nfgas/documentos/{ref}/eventos-fisco "
            "(tests/test_dfe_servicos_fisco.py); retorno incompleto não autoriza; consulta v1 exige escopo de "
            "transmissão e grava trilha (tests/test_dfe_servicos_prova.py); "
            "217 depois da emissão vira erro_envio no /v2; status do serviço por GET /v1/nfgas/status-servico e "
            "/v2/nfgas/status-servico (consStatServNFGas, 107/108/109, §4.4); retorno sintético"
        ),
    ),
    _nfgas(
        "cancelamento",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "evento 110111 sequência 1 (§6.1, L02) no eventoNFGas/evCancNFGas; 135 grava procEventoNFGas válido e "
            "cancela; 631 não é aceite (a repetição consulta, nunca reenvia; só o procEvento vinculado prova); repetição reenvia o mesmo evento assinado e outra justificativa é 409; L06/L07/L09 recusados sem ir à rede "
            "(tests/test_dfe_servicos_prova.py; L07 com a substituta emitida de verdade pela v1 e pela v2, finNF* 3 e gSub, "
            "tests/test_dfe_servicos_fisco.py); repetição não reenvia; intenção gravada antes do envio; retorno que não traz chave, tipo e "
            "sequência deste evento não prova nada (fica pendente, a consulta fecha: "
            "tests/test_nfgas_prova_evento.py); /v2 ONB-040/041/052, inclusive o cancelamento pedido pela v2 de "
            "nota já cancelada pela v1 (tests/test_nfgas_v2.py)"
        ),
    ),
    _nfgas(
        "cancelamento",
        dependencia=Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfgas_vinculacao.py",
        nota=(
            "NT 2026.001 v1.01 §3 e §4: 110300 (evVincPgto, um pgto, CNPJ do recebedor conferido, L11/1001) e "
            "110301 (evCancVincPgto, só de vinculação registrada, Q05), sequência 1 a 999, vigência pelo "
            "cronograma (homologação 06/04/2026, produção 04/05/2026), intenção reaproveitada na repetição, prova "
            "pela consulta; POST /v1/nfgas/{chave}/vincular-pagamento e /cancelar-vinculacao e /v2 eventos "
            "vinculacao_pagamento e cancelamento_vinculacao"
        ),
        escopo=Escopo(operacao="vinculação de pagamento (110300) e cancelamento dela (110301)"),
    ),
    _nfgas(
        "carta de correção",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFGAS_FONTES,
        fonte=_FONTE_EVENTOS_NFGAS,
    ),
    _nfgas(
        "inutilização",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFGAS_FONTES,
        fonte=_FONTE_SERVICOS_NFGAS + "; não há serviço de inutilização",
    ),
    _nfgas(
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFGAS_FONTES,
        fonte=_FONTE_EVENTOS_NFGAS + "; não há evento do destinatário",
    ),
    _nfgas(
        "distribuição DF-e",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_NFGAS_FONTES,
        fonte=_FONTE_SERVICOS_NFGAS + "; não há serviço de distribuição de DF-e",
    ),
    _nfgas(
        "contingência",
        dependencia=Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_contingencia_nfgas.py",
        nota=(
            "off-line (tpEmis 2, MOC §11) por POST /v1/nfgas/emitir com tipo_emissao 2: tpEmis na chave e no ide, "
            "dhCont/xJust, QR Code com sign RSA-SHA1 da chave conferido com a chave pública, nada transmitido, "
            "prazo do fim do primeiro dia útil seguinte; transmissão posterior com a mesma chave por POST "
            "/v1/contingencia/{chave}/transmitir (autorização sem prova fica sem_confirmacao); DANFGas com "
            "'EMITIDA EM CONTINGÊNCIA' e sem o protocolo (Anexo II §2.4); transporte falso. Também pelo /v2 (tpEmis 2), com estado em_contingencia, avisos de entrada e "
            "saída, regularização pela rota e pelo worker "
            "(tests/test_v2_contingencia_servicos.py, tests/test_v2_contingencia_worker.py)"
        ),
    ),
    _nfgas(
        "representação (PDF)",
        evidencia="tests/test_danfgas.py",
        nota=(
            "DANFGas pelo MOC NFGas Anexo II v1.00a (posições não reguladas): emitente com inscrição estadual, "
            "destinatário e instalação, identificação com chave em 11 blocos e protocolo, itens com CFOP, tarifa, "
            "ICMS, IBS estadual, municipal e CBS e sinal de dedução, tributos e taxa regulatória, leituras por "
            "equipamento, histórico de consumo, avisos, informações de pagamento, QR Code do XML, marca de "
            "homologação e de sem protocolo; GET /v1/nfgas/{chave}/danfgas e /v2 pdf. Pendência: o mascaramento "
            "do CPF (§2.3, 'a critério do emissor') não é aplicado" + _NOTA_SITUACAO_IMPRESSA
        ),
    ),
    _nfgas(
        "armazenamento",
        nota=(
            "XML assinado e nfgasProc gravados e devolvidos byte a byte, com ETag/X-Sha256 no /v2; outro tenant "
            "recebe 404 (tests/test_seguranca_bola.py)"
        ),
    ),
    _nfgas(
        "numeração",
        nota=(
            "reserva atômica por tenant + CNPJ emitente + modelo + série + ambiente (numeracao_identidade, CHECK "
            "ampliado na migration 0054); cinco requisições simultâneas, cada uma com app e sessão próprios, "
            "recebem 1 a 5; erro de leiaute devolve o número; /v2 reaproveita o número da rejeitada (ONB-022)"
        ),
    ),
)

#: Estado comprovado do CT-e OS por capacidade; o que não está aqui continua `NOT_STARTED`.
_ESTADO_CTE_OS: dict[str, tuple[Implementacao, Validacao, Dependencia, str, str]] = {
    "geração": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        _EVIDENCIA_INTEGRACAO_TRANSPORTES,
        _NOTA_GERACAO_TRANSPORTE.format(rota="POST /v1/transportes/cte-os")
        + "; tpServ 6 (pessoas, rodoOS com TAF), 7 (valores, sem modal) e 8 (excesso de bagagem, BP-e "
        "referenciado) pela rota, cada um no XSD do documento e do modal, com infCTeSupl/qrCodCTe (H128) "
        "conferido no XML que sai; IBS/CBS opcional (gIBSCBS, gTribSN, estorno, vTotDFe, tpRegimeIBSCBS) com as contas, o "
        "cClassTrib pela coluna do CT-e OS, 1055, 360, 365 e 531 (tests/test_cteos_ibscbs.py); fim da prestação no transporte de "
        "valores (380) pela data de emissão (tests/test_cteos_fim_da_prestacao.py); município, CNPJ/CPF e IE do tomador, "
        "CFOP e chave do BP-e (712, 713, 447, 536, 456, 541, 414, 542, 444, 445, 481, 482, 617, 676, 891) antes do "
        "certificado (tests/test_cteos_grupo_h.py), a 676 também pela vigência do CFOP na data de emissão "
        "(tests/test_cfop_emissao.py); a 753 (percurso) fica com o autorizador; complementar e "
        "substituição (tpCTe 1 e 3), seg, cobr, infGTVe, refCTeCanc e autXML com as regras locais do grupo H, "
        "inclusive as das NT 2023.001 (927), 2024.001 (933 a 936) e 2026.005 (909) "
        "(tests/test_onb_150_cteos_grupos.py); a GTV-e é só referenciada: o serviço não a emite",
    ),
    "validação XSD": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        _EVIDENCIA_INTEGRACAO_TRANSPORTES,
        _NOTA_XSD_TRANSPORTE.format(xsd="cteOS_v4.00.xsd", modal="cteModalRodoviarioOS_v4.00.xsd"),
    ),
    "assinatura": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        _EVIDENCIA_INTEGRACAO_TRANSPORTES,
        _NOTA_ASSINATURA_TRANSPORTE,
    ),
    "transmissão": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        "tests/test_cteos_transmissao.py",
        "CTeRecepcaoOSV4 com área de dados em GZip + Base64 (MOC 4.00 §3.4.1), transporte falso; "
        "endpoints da página oficial da SVRS em MG, MS, MT, PR, SP e RS e do catálogo de terceiro (ACBr) "
        "nas demais UFs; namespace do WSDL não lido (exige certificado de cliente)",
    ),
    "autorização síncrona": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        "tests/test_cteos_autorizacao.py",
        "retCTeOS sintético autorizado e rejeitado; cteOSProc validado em procCTeOS_v4.00.xsd; sem SEFAZ real",
    ),
    "consulta por chave/situação": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        "tests/test_cteos_consulta.py",
        "GET /v1/transportes/consulta?documento=cteos: consSitCTe 4.00 validado no XSD em produção e no "
        "teste, para o endpoint de modelo 67 da tabela; retConsSitCTe sintético validado no XSD; CT-e OS "
        "SEM_CONF reconciliado vira autorizado com cteOSProc validado em procCTeOS_v4.00.xsd; sem "
        "degradar autorizado, recusa protocolo de outra chave; 404 para outro tenant e para o CT-e 57 de "
        "mesma chave; transporte falso, sem SEFAZ real",
    ),
    "cancelamento": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        "tests/test_cteos_eventos.py",
        "POST /v1/transportes/cte-os/{chave}/cancelar: evento 110111 (MOC 4.00 §3.7.1, modelos 57 e 67) "
        "validado em eventoCTe e evCancCTe 4.00, nSeqEvento 1 (§6.2.1 O01), 135/134/136 gravam o "
        "procEventoCTe validado no XSD, 631 aceita sem prova (§5 N16); repetido não retransmite; vedado com "
        "CC-e registrada (O14) sem chamar o autorizador; prazo de 168 h só avisa (tests/test_cte_cancelamento_avisos.py); "
        "queda é 504 retentável com tentativa pendente; "
        "outro tenant 404; retEventoCTe sintético validado no XSD; sem SEFAZ real",
    ),
    "carta de correção": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        "tests/test_cteos_eventos.py",
        "POST /v1/transportes/cte-os/{chave}/carta-correcao: evento 110110 validado em eventoCTe e "
        "evCCeCTe 4.00 (xCondUso do XSD), nSeqEvento de 1 a 20 (§6.4.1 O01) sem consumir sequência na "
        "rejeição; igual à última registrada não retransmite; pendente repetida sai na mesma sequência; 631 "
        "sem pendente nossa é 409 EVENTO_SEQUENCIA_EM_USO; fora do XSD é 422 REGRA_LEIAUTE sem gravar nem "
        "transmitir; CT-e OS cancelado recusado sem chamar o autorizador (218); sem SEFAZ real",
    ),
    "representação (PDF)": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        "tests/test_golden_representacoes.py",
        "DACTE OS (formato dacte_os de POST /v1/representacoes): golden conferido contra o Anexo II do MOC "
        "4.00, item 4 (correlação XML do CT-e OS x DACTE OS: emitente, modal, tipo do CT-e e do serviço, "
        "CFOP, início/percurso/término, tomador, serviço e quantidade, componentes, ICMS, observações, "
        "todos os seguros, a partilha com a UF de término (fora do anexo, como no DACTE), modal rodoviário com TAF, veículo e proprietário, uso livre), chave em 11 blocos, "
        "protocolo com data, folhas numeradas, QR Code do qrCodCTe e marca de homologação; ponta a ponta a "
        "partir do cteOSProc guardado em tests/test_cteos_armazenamento.py; fora: medidas exatas dos "
        "quadros (o anexo só tem figura)" + _NOTA_SITUACAO_IMPRESSA,
    ),
    "armazenamento": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        "tests/test_cteos_armazenamento.py",
        "GET /v1/transportes/cte-os/{chave}/xml devolve o guardado byte a byte (relido depois de descartar "
        "o pool): cteOSProc validado no XSD quando autorizado, o CT-e OS assinado quando não; GET "
        "/v1/transportes/cte-os/{chave} dá a situação e os eventos; 404 para outro tenant e para o CT-e 57 "
        "de mesma chave",
    ),
    "distribuição DF-e": (
        Implementacao.IN_PROGRESS,
        Validacao.TESTED_INTEGRATION,
        Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        "tests/test_recebidos_cte_rotas.py",
        "o cteOSProc que vier no CTeDistribuicaoDFe é lido (procCTeOS_v4.00.xsd), gravado como modelo=cte e "
        "sai em DACTE OS em GET /v2/recebidos/{chave}/pdf (rota HTTP, PostgreSQL e transporte falso); a NT "
        "CT-e 2015.002 v1.00a (2015/2016, anterior ao modelo 67) não cita o CT-e OS. Pesquisa conferida em "
        "15/12/2026: nem o PL_CTeDistDFe_100, nem o MOC CT-e 4.00, nem a Relação de Serviços Web do Portal "
        "CT-e (que lista o CTeDistribuicaoDFe 1.00 do AN sem modelo) dizem se o modelo 67 entra. Falta: NT de "
        "distribuição do CT-e posterior à 2015.002, ou FAQ do Portal CT-e, que inclua (ou exclua) o modelo 67",
    ),
    "contingência": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        _EVIDENCIA_CONTINGENCIA_CTE,
        "POST /v1/transportes/cte-os/emitir: off-line (tipo_emissao 2, NT CT-e 2026.004 v1.02 §6) com "
        "dhCont/xJust (H004/H005), sign no QR Code (H131/H133), DACTE OS com o quadro da contingência e transmissão "
        "posterior pelo CTeRecepcaoOSV4 com a mesma chave e o mesmo XML (protocolo só desta chave e tpAmb); "
        "SVC-RS/SVC-SP (7/8) da UF (mapa oficial do portal CT-e, MOC CT-e 4.00 §11.2 c) e §11.3.3) com status 113 "
        "e autorização na SVC; transporte falso. EPEC nunca existiu no modelo 67 e FS-DA saiu (células por "
        "modalidade). DACTE OS do off-line sem protocolo com a expressão da FS-DA, MOC §11.3.2, "
        "que a NT 2026.004 §6 troca pelo off-line em H004/H005; falta confirmar num Anexo II atualizado",
    ),
    "numeração": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        "tests/test_cteos_rotas.py",
        "reserva por tenant, série e modelo 67, separada do CT-e 57; sem duplicidade sob 5 requisições simultâneas",
    ),
}

#: Capacidades que o leiaute 4.00 não tem para o modelo 67, com a fonte oficial; o teste citado em
#: `evidencia` lê os bytes oficiais (SHA-256 do manifesto) e confere cada frase citada.
_FONTE_SINCRONO_CTE_OS = (
    "MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a: 'Eliminação do Serviço de Autorização Assíncrono') "
    "e §3.3 (processamento síncrono); vale para o CT-e OS (item 1: 'CTe / CTe OS'), cuja recepção é o "
    "CTeRecepcaoOSV4 síncrono (§4.3)"
)
_NAO_APLICAVEL_CTE_OS: dict[str, str] = {
    "autorização assíncrona": _FONTE_SINCRONO_CTE_OS,
    "consulta de recibo": _FONTE_SINCRONO_CTE_OS
    + "; sem lote não há recibo, e o PL 4.00 (NT 2026.001 v1.01) não tem consReciCTe nem retConsReciCTe",
    "inutilização": (
        "MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a: 'Eliminação do serviço de Inutilização') e "
        "NT CT-e 2023.001 v1.03 §2 ('O Webservice de Inutilização deixa de existir', para CTe, CTeOS e "
        "GTVe); o PL 4.00 (NT 2026.001 v1.01) não tem inutCTe"
    ),
    "manifestação do destinatário": (
        "MOC CT-e 4.00, Visão Geral, §3.7.1 (relação dos tipos de evento): para o modelo 67 só 110110, "
        "110111, 110170 (revogado pela NT CT-e 2023.001 §5), 240130, 240131, 240140, 240170, 610110 e 610111; o tomador tem a prestação em "
        "desacordo (610110), e manifestação do destinatário não existe no CT-e OS"
    ),
}
_EVIDENCIA_NAO_APLICAVEL_CTE_OS = "tests/test_cteos_nao_aplicavel.py"


#: BP-e (modelo 63), E17.3: rota real `/v1/bpe` e `/v2/bpe/documentos`, PostgreSQL real e transporte falso.
_EVIDENCIA_BPE = "tests/test_bpe_rotas_v1.py"
_EVIDENCIA_BPE_FONTES = "tests/test_bpe_fontes.py"
_NOTA_UFS_BPE = (
    "; endpoints e QR Code só de MG, MS, MT, PR, SP e RS (página oficial de serviços, anomalias da página fora do "
    "catálogo): para as outras UFs não há fonte oficial de qual autorizador as atende (sources/manifest.yaml, "
    "nao_encontrado), e a emissão recusa"
)
_FONTE_SERVICOS_BPE = (
    "MOC BP-e 1.00b, Visão Geral, §3.1: o autorizador oferece recepção, consulta da situação, status do serviço e "
    "registro de eventos"
)
_FONTE_EVENTOS_BPE = (
    "MOC BP-e 1.00b, Visão Geral, §3.6: eventos do emitente 110111, 110115 e 110116 (e 110117, NT 2020.001; "
    "110300/110301, NT 2026.001; 112140, NT 2026.004 v1.02 §6); os demais são do fisco"
)


def _bpe(
    capacidade: str,
    implementacao: Implementacao = Implementacao.IMPLEMENTED,
    validacao: Validacao = Validacao.TESTED_INTEGRATION,
    dependencia: Dependencia = Dependencia.NONE,
    *,
    evidencia: str = _EVIDENCIA_BPE,
    nota: str = "",
    fonte: str = "",
    escopo: Escopo | None = None,
) -> Celula:
    return _c(
        "BP-e (63)",
        capacidade,
        implementacao,
        validacao,
        dependencia,
        evidencia,
        nota,
        fonte,
        escopo,
    )


_CELULAS_BPE = (
    _bpe(
        "geração",
        nota=(
            "POST /v1/bpe e /v2/bpe/documentos (BP-e normal, modais 1, 3 e 4): XML conferido contra o pedido (tags do "
            "leiaute + sufixo de unidade), chave do MOC §2.1 (cBP de 8), dhValidade da regra F55, xMun do IBGE, "
            "regras F07 a F104 do §5.3 antes de montar, base x alíquota NBR 5891 e somas exatas (tests/"
            "test_bpe_gerador.py). CNPJ numérico ou alfanumérico (NT Conjunta DF-e 2025.001: aceito do pedido ao cancelamento, "
            "422 CNPJ_ALFANUMERICO_NAO_ACEITO antes da implantação do ambiente; o TA sem data, docs/DECISOES.md). "
            "gTribSN e tpRegimeIBSCBS do Simples (NT 2026.005 v1.02, 1090, 1091 e 1100 a 1106; tests/test_simples_gtribsn.py). "
            "Fora: tpBPe 3, gMultaJuros, gCompraGov, ICMSUFFim e gDif/gDevTrib/gRed (409); tpBPe fora da tabela é 422; a "
            "compra governamental (347) e a CBS zero com gALCZFMCBS dependem de grupos que o pedido não tem. Alíquotas do ano (316, 321 e "
            "326) conferidas nos três tipos" + _NOTA_UFS_BPE
        ),
        fonte="docs/adr/0043-bpe-pacote-xsd-e-vigencias.md",
    ),
    _bpe(
        "validação XSD",
        nota=(
            "XML da rota validado no bpe_v1.00.xsd (PL_BPe_100b NT 2026.005 RTC SN 1.01, bytes do pacote oficial) "
            "carregado pelo teste; o XSD também roda em produção antes de gravar, e fora do leiaute é 422 "
            "REGRA_LEIAUTE sem gravar e sem consumir número; bpeProc, procEventoBPe, consSitBPe e consStatServBPe "
            "no XSD"
        ),
    ),
    _bpe(
        "assinatura",
        nota=(
            "infBPe assinado (RSA-SHA1, C14N, MOC §3.2); DigestValue e SignatureValue recalculados sem signxml com "
            "a chave do A1 de teste; um byte adulterado invalida; CNPJ-base do certificado = emitente (E03); sign "
            "do QR Code da contingência conferido com a chave pública"
        ),
    ),
    _bpe(
        "transmissão",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/bpe/emitir e /v2/bpe/documentos: SOAP 1.2 com bpeDadosMsg em GZip + Base64 (MOC §3.4) para a "
            "URL do catálogo; documento gravado e commitado antes da rede, já em voo (SEM_CONF: nada fica travado "
            "durante a rede) e relido com trava depois da resposta; `Idempotency-Key` obrigatória no /v1 (app.core.idempotencia_corpo, o modo de emissão fora da impressão: 422 sem ela, mesma chave e mesmo corpo, inclusive refeito em contingência, devolve o mesmo bilhete sem reenviar, outro corpo é IDEMPOTENCIA_CONFLITO, cota de emissão depois da repetição, envio em voo é IDEMPOTENCIA_EM_ANDAMENTO e a repetição depois de queda manda consultar); timeout é SEM_CONF (504), SOAP Fault 502, "
            "circuito aberto não envia e desfaz o em voo; produção desligada por padrão, por variante (bpe, bpe-tm, "
            "bpe-ta), conferida antes do certificado, do número, da linha e da rede, e a consulta em produção "
            "exige o escopo de emissão; cancelado e substituído não devolvem o 100 do protocolo; XML do "
            "autorizador pelo parser endurecido (ADR 0013); transporte falso, sem autorizador real"
            + _NOTA_UFS_BPE
        ),
    ),
    _bpe(
        "autorização síncrona",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "retBPe 100/150 só autoriza com protBPe desta chave e deste tpAmb, nProt de 15 dígitos (§8.5) e bpeProc "
            "válido no XSD; rejeição, 100 sem protocolo, nProt de 16, protBPe fora do leiaute e resposta atrasada "
            "sobre autorização gravada por outra transação não autorizam nem rebaixam; /v2 ONB-031 "
            "(tests/test_bpe_v2.py)"
        ),
    ),
    _bpe(
        "autorização assíncrona",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_BPE_FONTES,
        fonte=_FONTE_SERVICOS_BPE + " e §4.1 ('síncrona sem a formação de lotes')",
    ),
    _bpe(
        "consulta de recibo",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_BPE_FONTES,
        fonte=_FONTE_SERVICOS_BPE + "; sem lote não há recibo",
    ),
    _bpe(
        "consulta por chave/situação",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/bpe/{chave}/consultar e /v2 reconsultar: consSitBPe no XSD, completa a prova (bpeProc) e "
            "eventos sem desfecho (procEventoBPe 135 desta chave, ambiente e sequência), 101 marca cancelado; "
            "GET /v1/bpe/status (BPeStatusServico, §4.3: 107/108/109)"
        ),
    ),
    _bpe(
        "cancelamento",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "registro de eventos como tabela: 110111 (§7.1), 110115 (§7.2), 110116 com sequência até 99 (§7.3), "
            "110117 excesso de bagagem até 99 e recusado com não embarque (NT 2020.001 v1.01, J02 e J07; sem o grupo "
            "IBSCBS), 110300/110301 vinculação do pagamento e o cancelamento dela até 999 com a vigência do "
            "cronograma (NT 2026.001 v1.01) e 112140 (NT 2026.004 v1.02 §6) no XSD de cada tipo e no eventoBPe; "
            "135 grava procEventoBPe (só com prova válida no XSD, da mesma chave, tipo, sequência e ambiente; o evento lido pela "
            "consulta passa pela mesma conferência, no retorno e no pedido igual ao enviado) e "
            "só ela cancela; 134/136 registram sem cancelar, 631 sem prova NÃO é aceite (504, a tentativa fica "
            "pendente com o retorno bruto, a consulta fecha), rejeição grava; tentativa reservada sob a trava e a "
            "trava solta antes da rede (reservado_ate: duas iguais enviam uma, a reserva vencida reenvia os mesmos "
            "bytes, a resposta tardia não sobrescreve o desfecho); produção por variante (bpe, bpe-tm, bpe-ta) "
            "conferida antes do certificado e da rede; estado relido depois da trava, evento único compara o "
            "pedido; /v2 ONB-040/041/052"
        ),
    ),
    _bpe(
        "cancelamento",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        evidencia="",
        nota=(
            "XSD da NT 2026.006: eventos 110130 (confirmação do embarque) e 110131 (cancelamento dela), homologação "
            "02/2027 e produção 03/2027; o pacote de esquema não foi publicado até 2026-12-15 (sources/manifest.yaml, "
            "F-SVRS-BPE-NT2026006-100). Declarados no registro de eventos e recusados (409) até o XSD sair"
        ),
        escopo=Escopo(
            operacao="eventos 110130/110131 (NT 2026.006)", vigencia="homologação 02/2027"
        ),
    ),
    _bpe(
        "carta de correção",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_BPE_FONTES,
        fonte=_FONTE_EVENTOS_BPE + "; não há carta de correção",
    ),
    _bpe(
        "inutilização",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_BPE_FONTES,
        fonte=_FONTE_SERVICOS_BPE + "; não há serviço de inutilização",
    ),
    _bpe(
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_BPE_FONTES,
        fonte=_FONTE_EVENTOS_BPE + "; não há evento do destinatário",
    ),
    _bpe(
        "distribuição DF-e",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_BPE_FONTES,
        fonte=_FONTE_SERVICOS_BPE + "; não há serviço de distribuição de DF-e",
    ),
    _bpe(
        "contingência",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "off-line do MOC §12 (tpEmis 2): dhCont e xJust no ide (F07), sign RSA-SHA1 da chave no QR Code "
            "(§10.2), linha em documentos_contingencia com prazo até o fim do primeiro dia útil seguinte, DABPE "
            "'EMITIDO EM CONTINGÊNCIA / Pendente de autorização' e 2ª via, transmissão posterior com a mesma chave "
            "por /v1/contingencia (204 vira sem_confirmacao); só no /v1"
        ),
    ),
    _bpe(
        "representação (PDF)",
        evidencia="tests/test_bpe_dabpe.py",
        nota=(
            "DABPE pelo MOC BP-e 1.00b Anexo II (bobina de 80 mm, modelos 2.4.1 e 2.4.2): divisões I a VII, X a XII, trechos com "
            "CONEXÃO, valores com vírgula, passageiro, protocolo suprimido na contingência, marcas de homologação e "
            "contingência; com IBS e CBS por fora (vTotDFe diferente do valor total, de 2027) imprime também IBS, CBS e o total do "
            "DF-e com rótulo próprio (docs/DECISOES.md); GET /v1/bpe/{chave}/dabpe e /v2 pdf (ONB-051)"
            + _NOTA_SITUACAO_IMPRESSA
        ),
    ),
    _bpe(
        "armazenamento",
        nota=(
            "XML assinado e bpeProc gravados, relidos depois de descartar o pool byte a byte iguais à resposta, com "
            "ETag/X-Sha256; outro tenant recebe 404 (tests/test_seguranca_bola.py)"
        ),
    ),
    _bpe(
        "numeração",
        nota=(
            "reserva atômica por tenant + CNPJ emitente + modelo 63 + série + tpAmb (numeracao_identidade, a função comum "
            "app.dfe_servicos.numeracao; sem tabela própria); "
            "cinco requisições simultâneas recebem 1 a 5; erro de leiaute devolve o número; série esgotada recusa; "
            "/v2 reaproveita o número da rejeitada (ONB-022)"
        ),
    ),
)


#: BP-e TM e BP-e TA (variantes do modelo 63, ADR 0043 §4): rota real `/v1/bpe-tm` e `/v1/bpe-ta`, `/v2/bpe-tm/documentos` e
#: `/v2/bpe-ta/documentos`, PostgreSQL real e transporte falso.
_EVIDENCIA_BPE_VARIANTES = "tests/test_bpe_variantes_rotas_v1.py"
_NT_TM_FONTE = "sources/oficiais/bpe-nts-2026-12-15/BPe_NT-2020.002-BPeTM_v1.01.pdf"
_NT_TA_FONTE = "sources/oficiais/insumos-2026-12-03/bpe/notas-tecnicas/BP-e-TA-NT-BP-e-TA-NT-2025-002-RTC-v2.00.pdf"
_ADR_BPE = "docs/adr/0043-bpe-pacote-xsd-e-vigencias.md"
_UFS_TM = "; BPeRecepcaoTM só em MG e SVRS (página oficial de serviços): para as outras UFs a emissão recusa"
_UFS_TA = (
    "; BPeRecepcaoTA só na SVRS (página oficial de serviços): para as outras UFs a emissão recusa"
)
_NAO_APLICA_BPE = {
    "autorização assíncrona": "recepção 'síncrona sem a formação de lotes'",
    "consulta de recibo": "sem lote não há recibo",
    "carta de correção": "não há carta de correção entre os eventos do emitente",
    "inutilização": "não há serviço de inutilização",
    "manifestação do destinatário": "não há evento do destinatário",
    "distribuição DF-e": "não há serviço de distribuição de DF-e",
}


def _variante_bpe(
    documento: str,
    sufixo_rota: str,
    teste_gerador: str,
    nt: str,
    fonte_nt: str,
    ufs: str,
    notas: dict[str, str],
    celulas_extras: tuple[Celula, ...],
    representacao: Celula,
) -> tuple[Celula, ...]:
    def c(capacidade: str, **kw) -> Celula:
        return _c(
            documento,
            capacidade,
            kw.pop("impl", Implementacao.IMPLEMENTED),
            kw.pop("val", Validacao.TESTED_INTEGRATION),
            kw.pop("dep", Dependencia.NONE),
            kw.pop("evidencia", _EVIDENCIA_BPE_VARIANTES),
            kw.pop("nota", ""),
            kw.pop("fonte", ""),
            kw.pop("escopo", None),
        )

    base = [
        c("geração", nota=notas["geração"] + ufs, fonte=_ADR_BPE),
        c("validação XSD", nota=notas["xsd"]),
        c(
            "assinatura",
            evidencia=teste_gerador,
            val=Validacao.TESTED_LOCAL,
            nota="infBPe assinado (RSA-SHA1, C14N, MOC §3.2) com `Id` = 'BPe' + chave; XSD da variante valida o assinado",
        ),
        c("transmissão", dep=Dependencia.CREDENCIAMENTO, nota=notas["transmissão"] + ufs),
        c("autorização síncrona", dep=Dependencia.CREDENCIAMENTO, nota=notas["autorização"]),
    ]
    for capacidade, motivo in _NAO_APLICA_BPE.items():
        base.append(
            c(
                capacidade,
                impl=Implementacao.NOT_APPLICABLE,
                val=Validacao.NONE,
                evidencia=_EVIDENCIA_BPE_FONTES,
                fonte=f"{nt} ({fonte_nt}): {motivo}",
            )
        )
    base += [
        c(
            "consulta por chave/situação",
            dep=Dependencia.CREDENCIAMENTO,
            nota=f"POST /v1/{sufixo_rota}/{{chave}}/consultar e /v2 reconsultar pelo BPeConsulta do BP-e normal "
            "(a NT só muda a recepção): completa a prova e os eventos sem desfecho",
        ),
        c("cancelamento", dep=Dependencia.CREDENCIAMENTO, nota=notas["eventos"]),
        c(
            "contingência",
            dep=Dependencia.CREDENCIAMENTO,
            nota=notas["contingência"],
        ),
        representacao,
        c(
            "armazenamento",
            nota="XML assinado e prova gravados e relidos; outro tenant e a outra variante recebem 404 "
            "(tests/test_seguranca_bola.py)",
        ),
        c(
            "numeração",
            nota="a numeração é a do BP-e normal (mesma identidade tenant + CNPJ + série + tpAmb, tabela "
            "numeracao_identidade, modelo 63): a chave do TM/TA não pode existir no BP-e normal (NT TM, H40)",
        ),
    ]
    return (*base, *celulas_extras)


_CELULAS_BPE_TM = _variante_bpe(
    "BP-e TM (63)",
    "bpe-tm",
    "tests/test_bpe_tm_gerador.py",
    "NT BP-e 2020.002 v1.01",
    "§1",
    _UFS_TM,
    {
        "geração": (
            "POST /v1/bpe-tm e /v2/bpe-tm/documentos (tpBPe 4, modais 1, 3 e 4): viagens agregadas por equipamento "
            "contador (detBPeTM/det), regras H12 a H43 antes de montar, ICMS NBR 5891, somas exatas (tests/"
            "test_bpe_tm_gerador.py); IBS/CBS, gTribSN e tpRegimeIBSCBS do trecho, com IBSCBSTot e vTotDFe (NT 2026.005 "
            "v1.01; tests/test_simples_gtribsn.py). Fora: gCompraGov (409)"
        ),
        "xsd": "XML da rota validado no bpeTM_v1.00.xsd e o processado no procBPeTM_v1.00.xsd (pacote oficial)",
        "transmissão": (
            "POST /v1/bpe-tm/emitir e /v2/bpe-tm/documentos: SOAP 1.2 com bpeDadosMsg em GZip + Base64 para o "
            "BPeRecepcaoTM do catálogo; gravado antes do envio e relido com trava; Idempotency-Key obrigatória no /v1 (as regras do BP-e normal); produção desligada por padrão "
            "(modelo bpe-tm no tenant e escopo producao); transporte falso, sem autorizador real"
        ),
        "autorização": (
            "retBPe 100/150 só autoriza com protBPe desta chave e deste tpAmb, nProt de 15 dígitos e bpeTMProc "
            "válido no XSD; rejeição, queda, SOAP Fault, repetição, duplicidade (204) e outro tenant testados"
        ),
        "eventos": (
            "110111 (prazo de 168 h, J07a, é do autorizador), 110300 e 110301; o não embarque, o excesso de "
            "bagagem (I20a, 703) e o 112140 (1083) são recusados antes da rede (422) e o 110116 fica pendente."
            " Mesmas regras do BP-e normal: reserva da tentativa sem travar a rede, prova válida ou nada (631 sem prova não é aceite), produção por variante antes da rede."
        ),
        "contingência": (
            "off-line (tpEmis 2, regras H05 a H08): dhCont e xJust no ide, sem QR Code nem sign (o TM não tem "
            "infBPeSupl); linha de regularização e transmissão posterior ao BPeRecepcaoTM por /v1/contingencia"
        ),
    },
    (
        _c(
            "BP-e TM (63)",
            "geração",
            Implementacao.NOT_STARTED,
            Validacao.NONE,
            evidencia="",
            nota=(
                "IBS/CBS do TM (det/imp/IBSCBS e total/IBSCBSTot) e gCompraGov: o grupo existe no XSD e é opcional; "
                "o motor recusa (409) até montá-lo; o vTotDFe sai só conferido, sem IBS/CBS"
            ),
            escopo=Escopo(tributo="IBS/CBS no TM", versao="BPeTM"),
        ),
        _c(
            "BP-e TM (63)",
            "cancelamento",
            Implementacao.NOT_STARTED,
            Validacao.NONE,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
            evidencia="",
            nota=(
                "evento 110116 (alteração de poltrona) para tpBPe 4: a NT 2020.002 v1.01 não diz se o TM o aceita "
                "e o TM não tem poltrona; declarado e recusado (409) até a regra ser conhecida"
            ),
            escopo=Escopo(operacao="evento 110116 no TM"),
        ),
    ),
    _c(
        "BP-e TM (63)",
        "representação (PDF)",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia="tests/test_bpe_variantes_dabpe.py",
        fonte=(
            "NT BP-e 2020.002 v1.01 ("
            + _NT_TM_FONTE
            + "): a NT não cita DABPE nem leiaute de impressão e o "
            "TBPeTM termina em infRespTec e na assinatura, sem infBPeSupl/qrCodBPe, que a Divisão X do Anexo II "
            "do MOC exige; o motor recusa o DABPE do TM (409)"
        ),
    ),
)
_CELULAS_BPE_TA = _variante_bpe(
    "BP-e TA (63)",
    "bpe-ta",
    "tests/test_bpe_ta_gerador.py",
    "NT BP-e TA 2025.002 v2.00",
    "§4.1",
    _UFS_TA,
    {
        "geração": (
            "POST /v1/bpe-ta e /v2/bpe-ta/documentos (modal 2, tpBPe 0, tpCompra 0 e 1): voo, aeroportos IATA, "
            "IBS/CBS obrigatório sem ICMS, vTotDFe sempre montado, regras F12 a F73 e F140 (tests/"
            "test_bpe_ta_gerador.py); gTribSN e tpRegimeIBSCBS do Simples (NT 2026.005 v1.02, tests/"
            "test_simples_gtribsn.py). Fora: tpBPe 3, tpCompra 2, gMultaJuros, gCompraGov e diferimento, redução, "
            "devolução e tributação regular do IBS/CBS (409)"
        ),
        "xsd": "XML da rota validado no bpeTA_v1.00.xsd (pacote oficial); o processado não tem XSD publicado",
        "transmissão": (
            "POST /v1/bpe-ta/emitir e /v2/bpe-ta/documentos: SOAP 1.2 com bpeDadosMsg em GZip + Base64 para o "
            "BPeRecepcaoTA do catálogo; gravado antes do envio e relido com trava; Idempotency-Key obrigatória no /v1 (as regras do BP-e normal); produção desligada por padrão "
            "(modelo bpe-ta no tenant e escopo producao); transporte falso, sem autorizador real"
        ),
        "autorização": (
            "retBPe 100/150 só autoriza com protBPe desta chave e deste tpAmb e nProt de 15 dígitos; a prova "
            "gravada é o protBPe (GET .../protocolo), sem processado; rejeição, queda, SOAP Fault, repetição, "
            "duplicidade (204) e outro tenant testados"
        ),
        "eventos": (
            "110111, 110115, 112140, 110300 e 110301 (NT TA §2.6 e §6, NT 2026.004 §6, NT 2026.001): cancelamento "
            "recusado com não embarque (504) ou fornecimento não realizado (1086) e 112140 com não embarque "
            "(1084), antes da rede; 110116 e 110117 não constam da relação do TA (422)."
            " Mesmas regras do BP-e normal: reserva da tentativa sem travar a rede, prova válida ou nada (631 sem prova não é aceite), produção por variante antes da rede."
        ),
        "contingência": (
            "off-line (tpEmis 2, regras F05 a F08): dhCont e xJust no ide, sign RSA-SHA1 no QR Code, linha de "
            "regularização e transmissão posterior ao BPeRecepcaoTA por /v1/contingencia"
        ),
    },
    (
        _c(
            "BP-e TA (63)",
            "armazenamento",
            Implementacao.NOT_STARTED,
            Validacao.NONE,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
            evidencia="",
            nota=(
                "XML processado do TA: nenhum pacote oficial traz procBPeTA (o procBPe_v1.00.xsd só aceita BPe); "
                "o motor grava o protBPe como prova e não inventa a raiz do processado"
            ),
            escopo=Escopo(operacao="XML processado (procBPeTA)", versao="BPeTA"),
        ),
        _c(
            "BP-e TA (63)",
            "cancelamento",
            Implementacao.NOT_STARTED,
            Validacao.NONE,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
            evidencia="",
            nota=(
                "evento 112130 (Ajuste do BPe TA: NT TA §6.4 'PENDENTE DE ESPECIFICAÇÃO', sem XSD) e eventos "
                "110130/110131 no TA (NT 2026.006: XSD não publicado, homologação 02/2027); declarados e "
                "recusados (409)"
            ),
            escopo=Escopo(operacao="eventos 112130, 110130 e 110131 no TA"),
        ),
        _c(
            "BP-e TA (63)",
            "geração",
            Implementacao.NOT_STARTED,
            Validacao.NONE,
            evidencia="",
            nota=(
                "dhValidade do TA: a NT TA não traz a conta; o cliente informa e o autorizador decide. Regra F13 "
                "(UF de início = UF do emitente, 505): o corpo da NT a traz, o histórico da v1.06 a retira; o motor "
                "não a aplica (dúvida de interpretação relatada no ADR 0043 §4)"
            ),
            escopo=Escopo(requisito="dhValidade e F13", versao="BPeTA"),
        ),
    ),
    _c(
        "BP-e TA (63)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_bpe_variantes_dabpe.py",
        nota=(
            "DABPE do TA pelo MOC BP-e 1.00b Anexo II (a NT TA §1.1 remete a ele): o que o Anexo II regula e o XML "
            "do TA tem (origem e destino pelo ide, embarque, passageiro, componentes do TA, valores, chave, "
            "protocolo e QR Code), sem rótulo inventado para voo ou aeroporto; GET /v1/bpe-ta/{chave}/dabpe e /v2 pdf"
            + _NOTA_SITUACAO_IMPRESSA
        ),
    ),
)


def _celula_cte_os(capacidade: str) -> Celula:
    if capacidade in _ESTADO_CTE_OS:
        return _c("CT-e OS (67)", capacidade, *_ESTADO_CTE_OS[capacidade])
    if capacidade in _NAO_APLICAVEL_CTE_OS:
        return _c(
            "CT-e OS (67)",
            capacidade,
            Implementacao.NOT_APPLICABLE,
            evidencia=_EVIDENCIA_NAO_APLICAVEL_CTE_OS,
            fonte=_NAO_APLICAVEL_CTE_OS[capacidade],
        )
    return _c("CT-e OS (67)", capacidade, Implementacao.NOT_STARTED)


_CELULAS_CTE_OS = tuple(_celula_cte_os(capacidade) for capacidade in CAPACIDADES)

#: NF3e (modelo 66), E17.2: provas pela rota real `/v1/nf3e` e `/v2/nf3e/documentos`, PostgreSQL real e
#: autorizador dublê (nada sai da máquina). Fontes em `sources/oficiais/nf3e-2026-12-13/`.
_EVIDENCIA_NF3E_V1 = "tests/test_nf3e_rotas_v1.py"
_EVIDENCIA_NF3E_V2 = "tests/test_nf3e_contrato_v2.py"
_EVIDENCIA_NF3E_GERADOR = "tests/test_nf3e_gerador.py"
_ESTADO_NF3E: dict[str, tuple[Implementacao, Validacao, Dependencia, str, str]] = {
    "geração": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        _EVIDENCIA_NF3E_V1,
        "POST /v1/nf3e/emitir e POST /v2/nf3e/documentos: ide, emit, dest, acessante, gSub, gMed, itens com "
        "ICMS00/40/90 ou indSemCST, indDevolucao, PIS, COFINS, efetivos e IBSCBS, totais com sinal, gFat, gANEEL e infAdic; conferências do MOC "
        "(G110, G118-G120, G157, NT 2026.004 §7) e da ONB-013 com códigos estáveis; CFOP de 5250 a 5258, vigente na data "
        "de emissão (433, tests/test_cfop_emissao.py); chave com DV ASCII-48 "
        "(CNPJ alfanumérico); QR Code das UFs com endereço publicado (MG, MT, RS, SC). Fora: ajuste "
        "(descontinuado), retenções, ICMS-ST, tarifas, bandeiras, SCEE, valor líquido",
    ),
    "validação XSD": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        _EVIDENCIA_NF3E_GERADOR,
        "nf3e_v1.00.xsd do pacote da NT 2026.004 v1.02 (bytes oficiais, tests/test_nf3e_fontes.py) antes de "
        "gravar; retNF3e, retConsSitNF3e, retEventoNF3e, nf3eProc e procEventoNF3e validados ao chegar; fora "
        "do XSD é 422 REGRA_LEIAUTE sem gravar nem transmitir",
    ),
    "assinatura": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        _EVIDENCIA_NF3E_V1,
        "RSA-SHA1 + C14N em infNF3e (Visão Geral §3.2), Reference #NF3e<chave>; NF3e e evento conferidos sem "
        "signxml contra o A1 de TESTE do tenant (tests/verificacao_xmldsig.py), um byte adulterado reprova",
    ),
    "transmissão": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        _EVIDENCIA_NF3E_V1,
        "NF3eRecepcaoSinc com GZip + Base64 (Visão Geral §3.4.1, §4.3), transporte dublê; endpoints de MG, "
        "MS, MT, PR e RS/SVRS da página Serviços (data/endpoints_nf3e_oficial.json); namespace do WSDL não "
        "lido (mTLS), a relação UF -> SVRS das demais UFs é FONTE_OFICIAL_INDISPONIVEL; queda grava SEM_CONF, "
        "Fault grava FAULT, circuito aberto não grava; Idempotency-Key obrigatória no /v1 (repetida "
        "devolve a NF3e gravada, em voo é 409); produção pela habilitação nf3e do operador e o escopo da chave",
    ),
    "autorização síncrona": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        _EVIDENCIA_NF3E_V2,
        "retNF3e sintético autorizado (100 com nProt de 16), rejeitado, 100 sem protocolo e duplicidade (204/539, "
        "situação incerta até a consulta; o número do 539 não volta nem depois do 217); prova da ONB-031 "
        "(cStat, nProt 16, chave 66 com DV, tpAmb, dhRecbto); nf3eProc validado; /v2 idempotente por "
        "referência, substituição reaproveita o número; sem SEFAZ real",
    ),
    "consulta por chave/situação": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        _EVIDENCIA_NF3E_V1,
        "POST /v1/nf3e/{chave}/consultar e /v2/.../reconsultar: consSitNF3e validado no XSD; SEM_CONF vira "
        "autorizada com nf3eProc, 217 vira não autorizada (erro_envio no v2 depois da janela), 101 grava o "
        "cancelamento listado (101/102 sem o evento com prova não é autorizada), 110 (ajuste homologado, §4.5) só "
        "autoriza com o protNF3e da autorização; protocolo de outra chave ou de "
        "rejeição recusado sem gravar; prova gravada nunca é trocada, nem por resposta atrasada; em "
        "produção exige o escopo de emissão",
    ),
    "cancelamento": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        _EVIDENCIA_NF3E_V1,
        "evento 110111 (Visão Geral §6.1) validado em eventoNF3e e evCancNF3e, nSeqEvento 1 (L02), "
        "135/134/136 gravam procEventoNF3e validado; 631 fica sem prova até a consulta; intenção "
        "reservada por 3 min antes do envio, sem trava durante a rede; retorno sem ambiente, chave, tipo e "
        "sequência deste evento não é prova; substituição recusada sem chamar o autorizador (L08, 505); /v2 com idempotência e "
        "reconsulta do evento incerto. Vinculação de pagamento (110300/110301) tem linha própria",
    ),
    "representação (PDF)": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        "tests/test_nf3e_danf3e.py",
        "DANF3E (MOC NF3e 1.00a, Anexo II): divisões I, II, III (chave em 11 blocos, protocolo com data, QR "
        "Code do qrCodNF3e), IV com TOTAL, V, VIII (marca de homologação, sem protocolo e simulação), IX e "
        "X/XI conferidas no texto do PDF; determinístico; fora: posições e medidas (o anexo só tem figuras)"
        + _NOTA_SITUACAO_IMPRESSA,
    ),
    "armazenamento": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        _EVIDENCIA_NF3E_V1,
        "GET /v1/nf3e/{chave}/xml devolve o nf3eProc gravado (o assinado quando não autorizada) com X-Sha256; "
        "/v2/.../xml só com prova, com ETag; 404 para outro tenant",
    ),
    "numeração": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        _EVIDENCIA_NF3E_V1,
        "numeracao_identidade (núcleo comum, migration 0049) por tenant + CNPJ + série + tpAmb; sem duplicidade sob 5 requisições "
        "simultâneas; recusa local devolve o número; circuito aberto não consome; série esgotada recusada",
    ),
    "contingência": (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        "tests/test_nf3e_contingencia.py",
        "off-line (tpEmis 2, Visão Geral §11 e §11.1): POST /v1/nf3e/emitir com tipo_emissao 2 emite sem "
        "transmitir, com tpEmis 2 na chave, dhCont/xJust (Anexo I G04 a G06, G08) e sign RSA-SHA1 da chave no QR "
        "Code (§9.2; G167/G169); prazo até o fim do 1º dia útil seguinte (sem feriados); DANF3E com 'EMITIDO EM "
        "CONTINGÊNCIA / Pendente de autorização' na Divisão III (Anexo II §2.7); transmissão posterior por "
        "/v1/contingencia com a mesma chave e o mesmo XML, prova só do protocolo da chave, resposta atrasada "
        "relida com trava. Não há SVC na NF3e; a UF pode recusar o off-line (G07, 418)",
    ),
}
_SERVICOS_NF3E = (
    "MOC NF3e 1.00a, Visão Geral, §3.3 (serviços: recepção de lote, retorno, recepção síncrona, consulta "
    "situação, registro de evento e status; não há inutilização nem distribuição de DF-e)"
)
_EVENTOS_NF3E = (
    "MOC NF3e 1.00a, Visão Geral, Relação dos Tipos de Evento (p. 25): do emitente só 110111 "
    "Cancelamento (a NT 2026.001 v1.01 acrescenta 110300/110301, linha própria); os demais (240140, 240150, "
    "240170) são do Fisco; carta de correção e manifestação não existem"
)
_NAO_APLICAVEL_NF3E: dict[str, str] = {
    "autorização assíncrona": (
        "NF3e NT 2024.002 v1.01 §1 (Desativação do Serviço de Recepção de Lotes, produção 07/10/2024: "
        "'Migrar para recepção síncrona!')"
    ),
    "consulta de recibo": "NF3e NT 2024.002 v1.01 §1 (o retorno recepção também foi desativado)",
    "inutilização": _SERVICOS_NF3E,
    "distribuição DF-e": _SERVICOS_NF3E,
    "carta de correção": _EVENTOS_NF3E,
    "manifestação do destinatário": _EVENTOS_NF3E,
}
_EVIDENCIA_NAO_APLICAVEL_NF3E = "tests/test_nf3e_fontes.py"


def _celula_nf3e(capacidade: str) -> Celula:
    if capacidade in _NAO_APLICAVEL_NF3E:
        return _c(
            "NF3e (66)",
            capacidade,
            Implementacao.NOT_APPLICABLE,
            evidencia=_EVIDENCIA_NAO_APLICAVEL_NF3E,
            fonte=_NAO_APLICAVEL_NF3E[capacidade],
        )
    return _c("NF3e (66)", capacidade, *_ESTADO_NF3E[capacidade])


_CELULAS_NF3E = (
    *(_celula_nf3e(capacidade) for capacidade in CAPACIDADES),
    _c(
        "NF3e (66)",
        "vinculação de pagamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        "tests/test_nf3e_vinculacao.py",
        "eventos do emitente (o emissor do DFe, com o certificado do CNPJ-base) 110300 Vinculação do Pagamento e "
        "110301 Cancelamento da vinculação (NT NF3e 2026.001 v1.01 §3 e §4), pelo /v2/nf3e/documentos/{ref}/"
        "eventos: evVincPgto/evCancVincPgto no XSD oficial, sequência 1 a 999 por tipo (L02/Q02), CNPJ do "
        "recebedor conferido (L11, 1001), prova só do retorno deste evento, idempotência, reconsulta do incerto "
        "e cancelamento pelo protocolo da vinculação (Q05). Vale a partir de 06/04/2026 em homologação e "
        "04/05/2026 em produção (cronograma da NT, p. 3), conferido pela data do dhEvento; o split payment que "
        "dá uso aos campos está previsto para 2027 (NT p. 3). Códigos de tpMeioPgto: conferidos pela "
        "autoridade (L12, 1003), a tabela é do IT DFe ainda não publicado",
        escopo=Escopo(operacao="110300 e 110301", vigencia="hom. 2026-04-06; prod. 2026-05-04"),
    ),
)

_REGIMES_TRIBUTARIOS = ("Simples Nacional", "MEI", "Lucro Presumido", "Lucro Real")
_TRIBUTOS_UNIVERSAIS = (
    "ICMS",
    "ICMS-ST",
    "FCP",
    "FECOP",
    "DIFAL",
    "IPI",
    "PIS",
    "COFINS",
    "ISS",
    "CBS",
    "IBS",
    "IS",
)


_EVIDENCIA_REGIMES = "tests/test_motor_tributario_regimes.py"
_EVIDENCIA_SIMPLES_DAS = "tests/test_motor_tributario_simples_das.py"
_EVIDENCIA_NAO_APLICAVEL_TRIBUTOS = "tests/test_motor_tributario_nao_aplicavel.py"
_ROTA_REGIMES = "POST /v1/tributario/regime/calcular"
#: Lucro Presumido e Lucro Real: o que o cálculo por regime faz por tributo (`app/tributario/regimes.py`).
_REGIMES_LP_LR = {
    "ICMS": (
        "base = produto + frete + seguro + outras - desconto incondicional (+ IPI quando "
        "`ipi_na_base`), com redução informada (LC 87/1996, art. 13, I e §§1º e 2º); grupo ICMS00/20 "
        "validado no XSD pelo /v2"
    ),
    "ICMS-ST": (
        "base da ST com IPI e MVA informada, redução da ST, menos o ICMS próprio (LC 87/1996, art. 8º, "
        "II e §5º; Convênio ICMS 142/2018, cl. 11ª e 13ª); ICMS10/70 aceito pela conferência do /v2"
    ),
    "FCP": (
        "FCP próprio na base do ICMS (MOC N17c), FCP-ST na base da ST e FCP do destino no DIFAL; "
        "alíquota da UF informada"
    ),
    "DIFAL": (
        "venda interestadual a não contribuinte: base única (Convênio ICMS 236/2021) ou base dupla "
        "(LC 87/1996, art. 13, IX, b, e §6º, redação da LC 190/2022), escolhida pelo chamador; partilha "
        "100% ao destino (EC 87/2015, ADCT art. 99, V); redução de base do destino informada (Convênio ICMS "
        "153/2015, cl. 1ª, §1º, versionado; com FCP do destino ou redução na origem, pendente com a lei da UF que "
        "falta); ICMSUFDest validado no XSD pelo /v2"
    ),
    "IPI": (
        "valor total da operação com frete e despesas (RIPI, art. 190, §1º) x alíquota da TIPI informada; "
        "com desconto fica pendente até a base vir no pedido (art. 190, §3º sem fonte de validade)"
    ),
    "PIS": "",
    "COFINS": "",
    "ISS": (
        "preço do serviço (LC 116/2003, art. 7º) x alíquota municipal informada, máximo de 5% (art. 8º, II); "
        "grupo ISSQN (MOC 7.0, Anexo I, U01) com cMunFG, cListServ, indISS e indIncentivo informados (sem eles, "
        "GRUPO_ISSQN pendente), emitido pelo /v2 e validado no XSD"
    ),
}
_PIS_COFINS_POR_REGIME = {
    "Lucro Presumido": (
        "cumulativo (Lei 10.637/2002, art. 8º, II; Lei 10.833/2003, art. 10, II): PIS 0,65% (Lei "
        "9.715/1998, art. 8º, I) e COFINS 3% (Lei 9.718/1998, art. 8º) por padrão; a exclusão do ICMS da "
        "base é informada pelo chamador (sem ela o tributo fica pendente)"
    ),
    "Lucro Real": (
        "não cumulativo: PIS 1,65% (Lei 10.637/2002, art. 2º) e COFINS 7,6% (Lei 10.833/2003, art. 2º) por "
        "padrão, ICMS da operação fora da base (art. 1º, §3º, XIV)"
    ),
}
#: Simples Nacional: parcela do tributo no DAS pela prévia (`app/tributario/simples_previa.py`).
_SIMPLES_DAS = {
    "ICMS": "Anexos I e II",
    "IPI": "Anexo II",
    "PIS": "Anexos I a V",
    "COFINS": "Anexos I a V",
    "ISS": "Anexos III a V",
}
#: MEI: LC 123/2006, art. 18-A, §3º (texto conferido em `tests/test_motor_tributario_nao_aplicavel.py`).
_MEI_NAO_APLICAVEL = {
    "ICMS": "V, b: ICMS em valor fixo mensal no DAS, sem cálculo por operação",
    "ISS": "V, c: ISS em valor fixo mensal no DAS, sem cálculo por operação",
    "IPI": "VI: isenção do IPI (art. 13, II), ressalvado o §1º do art. 13 (importação)",
    "PIS": "VI: isenção do PIS (art. 13, V), ressalvado o §1º do art. 13 (importação)",
    "COFINS": "VI: isenção da COFINS (art. 13, IV), ressalvado o §1º do art. 13 (importação)",
}


#: Reavaliação de 2026-12-13 (Emenda 02), anexada à nota do motor tributário: o que a API do Integra Contador diz.
_NOTA_SIMPLES_CBS_IBS = (
    "reavaliada em 2026-12-13 com a regra do PGDAS de 2027: a Receita informa que o PGDAS-D passa a determinar as "
    "alíquotas efetivas de IBS e CBS do Simples Nacional a partir dos PA 11/2026 e 12/2026, com regime de competência "
    "único em 2027 e folha de salários dos últimos 12 meses (F-PGDASD-REFORMA-FAZENDA-20261113 e "
    "F-PGDASD-REFORMA-SIMPLES-20261113). Pela API do Integra Contador o contrato publicado do PGDAS-D (changelog de "
    "2026-11-03) só acrescenta folhasSalario e o domínio de tributos não tem IBS nem CBS: a transmissão desses dois "
    "tributos pela API não tem contrato oficial (dependência FONTE_OFICIAL_INDISPONIVEL; `nao_encontrado` do "
    "manifesto, EMENDA-02)"
)


@dataclass(frozen=True)
class TrechoLegal:
    """Texto literal de um ato versionado em `sources/oficiais/`; o teste o procura nos bytes do arquivo."""

    arquivo: str
    dispositivo: str
    trecho: str


_LC123_HTML = "sources/oficiais/lc123/lcp123.htm"
_LC214_HTML = "sources/oficiais/insumos-2026-12-03/lc-214-2025.htm"
_CGSN140_JSON = (
    "sources/oficiais/motor-tributario-2-2026-12-13/resolucao-cgsn-140-2018-vigente.json"
)
_ISENCAO_MEI = TrechoLegal(
    _LC123_HTML,
    "LC 123/2006, art. 18-A, §3º, VI",
    "o MEI terá isenção dos tributos referidos nos incisos I a VI do caput daquele artigo",
)
#: Toda célula `NOT_APPLICABLE` do MEI cita o trecho que a sustenta. Sem trecho no repositório a célula não pode ser
#: N/A: `tests/test_motor_tributario_nao_aplicavel.py` procura cada trecho no arquivo e exige um por célula N/A.
TRECHOS_MEI_NAO_APLICAVEL: dict[str, tuple[TrechoLegal, ...]] = {
    "ICMS": (
        TrechoLegal(
            _LC123_HTML,
            "LC 123/2006, art. 18-A, §3º, V, b",
            "b) R$ 1,00 (um real), a título do imposto referido no inciso VII do caput do art. 13",
        ),
    ),
    "ISS": (
        TrechoLegal(
            _LC123_HTML,
            "LC 123/2006, art. 18-A, §3º, V, c",
            "c) R$ 5,00 (cinco reais), a título do imposto referido no inciso VIII do caput",
        ),
    ),
    "IPI": (_ISENCAO_MEI,),
    "PIS": (_ISENCAO_MEI,),
    "COFINS": (_ISENCAO_MEI,),
    "ICMS-ST": (
        TrechoLegal(
            _CGSN140_JSON,
            "Resolução CGSN 140/2018, art. 103, caput e V",
            "V - atribuições da qualidade de substituto tributário",
        ),
        TrechoLegal(
            _CGSN140_JSON,
            "Resolução CGSN 140/2018, art. 103, caput",
            "Durante a vigência da opção pelo Simei, não se aplicam ao MEI:",
        ),
    ),
    "CBS": (
        TrechoLegal(
            _LC214_HTML,
            "LC 214/2025, art. 348, III, c (2026)",
            "c) não serão aplicadas em relação às operações dos contribuintes optantes pelo Simples Nacional",
        ),
        TrechoLegal(
            _LC214_HTML,
            "LC 123/2006, art. 18-A, §3º, V, d, na redação do art. 517 da LC 214/2025 (2027 em diante)",
            "d) IBS e CBS nos valores discriminados no Anexo VII desta Lei Complementar",
        ),
    ),
}
TRECHOS_MEI_NAO_APLICAVEL["IBS"] = TRECHOS_MEI_NAO_APLICAVEL["CBS"]


def _nota_com_trecho(tributo: str, comportamento: str) -> str:
    citacoes = "; ".join(
        f'{trecho.dispositivo}: "{trecho.trecho}"' for trecho in TRECHOS_MEI_NAO_APLICAVEL[tributo]
    )
    return f"{citacoes}. {comportamento}"


_EVIDENCIA_SIMPLES_MEI = "tests/test_motor_tributario_simples_mei.py"
_EVIDENCIA_IBS_CBS = "tests/test_motor_tributario_ibs_cbs.py"
_EVIDENCIA_FECOP = "tests/test_motor_tributario_fecop.py"
#: Simples e MEI fora do DAS (`app/tributario/regimes.py`, Resolução CGSN 140/2018 versionada).
_FORA_DO_DAS = {
    ("Simples Nacional", "ICMS-ST"): (
        "substituto optante: [base x (1 + MVA) x alíquota interna] - dedução pela alíquota interna ou "
        "interestadual (Res. CGSN 140/2018, art. 5º, XII, a, e art. 28, §§1º a 3º); grupo ICMSSN201/202 validado no "
        "XSD pelo /v2 com CRT 1"
    ),
    ("Simples Nacional", "FCP"): (
        "FCP-ST sobre a base da ST (NT 2016.002, N23d) e FCP do destino no DIFAL da entrada; o FCP próprio segue o "
        "ICMS no DAS e o pedido é recusado com FCP_PROPRIO_DO_SIMPLES_NO_DAS"
    ),
    ("Simples Nacional", "DIFAL"): (
        "entrada de outra UF: diferença entre a alíquota interna e a interestadual (Res. CGSN 140/2018, art. 5º, "
        "XII, h), base única ou dupla (LC 87/1996, art. 13, IX, b, e §6º); a venda a não contribuinte sai pendente "
        "(o art. 5º, XII, não a lista)"
    ),
    ("MEI", "DIFAL"): (
        "entrada de outra UF pelo art. 5º, XII, h, que o MEI observa (Res. CGSN 140/2018, art. 103, §2º); venda a "
        "não contribuinte pendente"
    ),
    ("MEI", "FCP"): (
        "FCP do destino no DIFAL da entrada; o FCP próprio está no valor fixo (LC 123/2006, art. 18-A, §3º, V, b) e "
        "o FCP-ST não existe sem substituição (Res. CGSN 140/2018, art. 103, V): pedido recusado com "
        "REGIME_MEI_FCP_SO_NO_DIFAL"
    ),
}
#: Não aplicáveis com o dispositivo lido no texto versionado.
_NAO_APLICAVEL_REFORMA_MEI = {
    "ICMS-ST": (
        _EVIDENCIA_SIMPLES_MEI,
        "Resolução CGSN 140/2018, art. 103, V: não se aplicam ao MEI as atribuições da qualidade de substituto "
        "tributário (LC 123/2006, art. 18-A, §14)",
        "POST /v1/tributario/regime/calcular com regime=mei e ICMS_ST volta 422 REGIME_MEI_SEM_SUBSTITUICAO_TRIBUTARIA",
    ),
    "CBS": (
        _EVIDENCIA_IBS_CBS,
        "LC 214/2025, art. 348, III, c (2026: alíquotas não se aplicam ao optante) e LC 123/2006, art. 18-A, §3º, "
        "V, d, na redação do art. 517 da LC 214/2025 (de 03/2027 em diante: valor fixo mensal do Anexo VII; antes não há incidência)",
        "a rota devolve a linha CBS com situacao=nao_aplicavel e o dispositivo",
    ),
    "IBS": (
        _EVIDENCIA_IBS_CBS,
        "LC 214/2025, art. 348, III, c (2026: alíquotas não se aplicam ao optante) e LC 123/2006, art. 18-A, §3º, "
        "V, d, na redação do art. 517 da LC 214/2025 (de 03/2027 em diante: valor fixo mensal do Anexo VII; antes não há incidência)",
        "a rota devolve a linha IBS com situacao=nao_aplicavel e o dispositivo",
    ),
}
_IBS_CBS_REGULAR = (
    "base do art. 12 da LC 214/2025 menos ICMS, FCP, DIFAL, FCP do destino, PIS, COFINS e ISS do pedido (§2º, "
    "V); o não pedido sem declaração em ibs_cbs.nao_incidentes nem regra do regime ou da "
    "operação deixa IBS e CBS pendentes; 2026: IBS 0,1% estadual (art. 343) e CBS 0,9% (art. 346); 2027-2028: IBS 0,05% + 0,05% "
    "(art. 344) e CBS com a alíquota informada (art. 347); sem ela, 10,4% em 2027 (Tabela de Alíquotas da CBS, "
    "Resolução do Senado Federal 61/2026) e pendente em 2028; em 01 e 02/2027 o destaque é teste, sem incidência; 2029 em diante pendente (art. 18, "
    "§8º); CST 000 e cClassTrib 000001 pela tabela da IT 2025.002 v1.80; grupo IBSCBS validado no XSD pelo /v2"
)
_EVIDENCIA_SIMPLES_LC214 = "tests/test_simples_lc214.py"
#: Simples x CBS/IBS de 2027 em diante: parcela no DAS pela prévia; por item, pendente (pesquisa na nota).
_SIMPLES_REFORMA = (
    "POST /v1/tributario/simples/previa de 2027-03 em diante (01 e 02/2027 seguem com PIS e Cofins): parcela da {t} no DAS pela partilha dos Anexos I a "
    "V da Resolução CGSN 196/2026 (redação de 2027 dos anexos da LC 123), uma tabela por vigência (2027-2028, 2029 a "
    "2032 e 2033 em diante), extraída dos PDF por scripts/extrair_simples_cgsn196.py e comparada célula a célula com a "
    "LC 214/2025 (tests/test_simples_cgsn196.py); 2026 não aplicável (art. 348, III, c) e regime regular do art. 41, §3º, por "
    "item em POST /v1/tributario/regime/calcular. Pesquisa de 2026-12-14: a NT 2026.005 v1.01 (portal da NF-e, "
    "versionada) cria o grupo gTribSN do item, mas o valor parte da receita bruta atribuída ao item (vRBSNitem) por "
    "algoritmo do CGIBS e da RFB não publicado; por item a rota devolve pendente com essa fonte faltante"
)
_IS_PENDENTE = (
    "fato gerador anterior a 01/03/2027: não aplicável (comunicado conjunto RFB/CGIBS de 23/12/2026, item 1). Dele em "
    "diante a rota devolve IS pendente com fonte_faltante, e IBS e CBS com IS no pedido também. As fontes existem desde "
    "12/2026: Lei 15.588/2026 (arts. 19 a 27) e tabelas do IT 2026.004 v1.00, extraídas por "
    "scripts/extrair_imposto_seletivo.py e consultadas e conferidas por data em GET /v1/tabelas/imposto-seletivo "
    "(tests/test_imposto_seletivo_tabelas.py). Falta o cálculo, com desenho em docs/DECISOES.md: a rota não recebe NCM, "
    "EX TIPI, quantidade, preço no varejo nem os ajustes do veículo; e o grupo IS da NF-e e suas regras (UB01-10 a "
    "UB07-10) seguem 'Implementação Futura' na NT 2025.002"
)


def _celula_tributaria(regime: str, tributo: str) -> Celula:
    escopo = Escopo(regime=regime, tributo=tributo)
    capacidade = CAPACIDADES_UNIVERSAIS[10]
    documento = "Motor tributário universal"
    implementada = None
    if (regime, tributo) in _FORA_DO_DAS:
        implementada = (_EVIDENCIA_SIMPLES_MEI, _FORA_DO_DAS[(regime, tributo)])
    elif tributo == "FECOP":
        implementada = (
            _EVIDENCIA_FECOP,
            "FECOP é o fundo estadual do ADCT, art. 82 (EC 31/2000; LC CE 37/2003 na redação da LC CE 76/2009) e sai "
            "pelos campos do FCP do leiaute (NT 2016.002), como o FCP do regime",
        )
    elif regime in _PIS_COFINS_POR_REGIME and tributo in ("CBS", "IBS"):
        implementada = (_EVIDENCIA_IBS_CBS, _IBS_CBS_REGULAR)
    if implementada is not None:
        return _c(
            documento,
            capacidade,
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            evidencia=implementada[0],
            nota=(
                f"{_ROTA_REGIMES}: {implementada[1]}. Memória com fundamento, passos, versão da regra e fontes com "
                "sha256; parâmetro que falta = pendente com fonte_faltante"
            ),
            escopo=escopo,
        )
    if regime == "MEI" and tributo in _NAO_APLICAVEL_REFORMA_MEI:
        evidencia, fonte, nota = _NAO_APLICAVEL_REFORMA_MEI[tributo]
        return _c(
            documento,
            capacidade,
            Implementacao.NOT_APPLICABLE,
            evidencia=evidencia,
            fonte=fonte,
            nota=_nota_com_trecho(tributo, nota),
            escopo=escopo,
        )
    if regime == "Simples Nacional" and tributo in ("CBS", "IBS"):
        return _c(
            documento,
            capacidade,
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
            evidencia=_EVIDENCIA_SIMPLES_LC214,
            nota=f"{_SIMPLES_REFORMA.format(t=tributo)}. {_NOTA_SIMPLES_CBS_IBS}",
            escopo=escopo,
        )
    if tributo == "IS":
        return _c(
            documento,
            capacidade,
            Implementacao.IMPLEMENTATION_PENDING,
            evidencia=_EVIDENCIA_IBS_CBS,
            nota=_IS_PENDENTE,
            escopo=escopo,
        )
    if regime in _PIS_COFINS_POR_REGIME and tributo in _REGIMES_LP_LR:
        detalhe = _REGIMES_LP_LR[tributo] or _PIS_COFINS_POR_REGIME[regime]
        return _c(
            documento,
            capacidade,
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            evidencia=_EVIDENCIA_REGIMES,
            nota=(
                f"{_ROTA_REGIMES}: {detalhe}. Memória com base, alíquota, redução, valor, fundamento, passos, "
                "versão da regra e fontes com sha256; parâmetro que falta = pendente com fonte_faltante"
            ),
            escopo=escopo,
        )
    if regime == "Simples Nacional" and tributo in _SIMPLES_DAS:
        return _c(
            documento,
            capacidade,
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            evidencia=_EVIDENCIA_SIMPLES_DAS,
            nota=(
                f"POST /v1/tributario/simples/previa: parcela do {tributo} no DAS pela partilha da LC "
                f"123/2006 ({_SIMPLES_DAS[tributo]}, art. 18); até 2026, teto de 5% do ISS e 6ª faixa com sublimite "
                "não excedido pela Resolução CGSN 140/2018, art. 21, III, a e b; fora do DAS (art. 13, §1º: DIFAL e ST "
                "do substituto) em POST /v1/tributario/regime/calcular; receita segregada, fator R e sublimite em "
                "POST /v1/tributario/simples/apuracao"
            ),
            escopo=escopo,
        )
    if regime == "MEI" and tributo in _MEI_NAO_APLICAVEL:
        return _c(
            documento,
            capacidade,
            Implementacao.NOT_APPLICABLE,
            evidencia=_EVIDENCIA_NAO_APLICAVEL_TRIBUTOS,
            fonte=f"LC 123/2006, art. 18-A, §3º, {_MEI_NAO_APLICAVEL[tributo]}",
            nota=_nota_com_trecho(
                tributo,
                "POST /v1/tributario/regime/calcular com regime=mei volta 422 TRIBUTO_NAO_SUPORTADO",
            ),
            escopo=escopo,
        )
    return _c(
        documento,
        capacidade,
        Implementacao.NOT_STARTED,
        nota="combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial",
        escopo=escopo,
    )


#: Operações ABRASF 2.04 ligadas ao fluxo de emissão (`app/nfse/emissao_municipal.py`).
_ABRASF_204_NO_FLUXO = {
    "emissão": "GerarNfse por POST /v1/emissoes e por linha do /v1/lotes",
    "consulta": "ConsultarNfsePorRps no ambíguo, na reconciliação e no varredor",
    "cancelamento": "CancelarNfse por POST /v1/emissoes/{id}/cancelamento",
    "substituição": (
        "SubstituirNfse por POST /v1/emissoes/{id}/substituicao: pedido e RPS assinados, XSD antes de "
        "sair, trava da fatura (uma substituição por vez), desfecho ambíguo consultado por RPS antes de qualquer "
        "reenvio e antiga cancelada só depois da consulta dela, laudo e métrica como a emissão"
    ),
    "lote síncrono": (
        "RecepcionarLoteRpsSincrono por POST /v1/nfse/lotes-rps com sincrono=true: as notas voltam na "
        "chamada, conferidas contra os RPS enviados"
    ),
    "serviços prestados": "ConsultarNfseServicoPrestado por GET /v1/nfse/municipal/prestadas (leitura)",
    "serviços tomados": "ConsultarNfseServicoTomado por GET /v1/nfse/municipal/tomadas (leitura)",
    "faixa de NFS-e": "ConsultarNfsePorFaixa por GET /v1/nfse/municipal/faixa (leitura)",
}

#: Operações do WSDL 2.04 além de emissão, consulta por RPS e cancelamento, com a capacidade universal em
#: que cada uma conta. Só o padrão ABRASF as tem: um driver municipal específico não nasce com elas.
_ABRASF_204_OUTRAS_OPERACOES = (
    ("substituição", CAPACIDADES_UNIVERSAIS[0]),
    ("lote síncrono", CAPACIDADES_UNIVERSAIS[0]),
    ("serviços prestados", CAPACIDADES_UNIVERSAIS[1]),
    ("serviços tomados", CAPACIDADES_UNIVERSAIS[1]),
    ("faixa de NFS-e", CAPACIDADES_UNIVERSAIS[1]),
)


#: Teste de cada operação que não é de emissão, consulta por RPS ou cancelamento.
_EVIDENCIA_ABRASF_OPERACOES = {
    "substituição": "tests/test_nfse_substituicao_municipal.py",
    "lote síncrono": _EVIDENCIA_ABRASF_LOTE,
    "serviços prestados": "tests/test_nfse_consultas_municipais.py",
    "serviços tomados": "tests/test_nfse_consultas_municipais.py",
    "faixa de NFS-e": "tests/test_nfse_consultas_municipais.py",
}

_NOTA_DRIVER_ESPECIFICO = (
    "sem padrão documentado e sem município indicado pelo dono não há driver a escrever (D4 e D12 em "
    "docs/DEPENDENCIAS-DO-DONO.md); Goiânia é aderente ao Emissor Nacional e não ganha driver ABRASF "
    "sem confirmação (missão V7, E13)"
)


def _celulas_universais() -> tuple[Celula, ...]:
    celulas: list[Celula] = []

    # O padrão é chave da célula. A matriz não infere cobertura municipal a partir de ABRASF.
    for documento, padrao, versao in (
        ("NFS-e municipal (ABRASF)", "ABRASF", "2.04"),
        ("NFS-e municipal por padrão", "driver municipal específico", "por documentar"),
    ):
        for operacao, capacidade in (
            ("emissão", CAPACIDADES_UNIVERSAIS[0]),
            ("consulta", CAPACIDADES_UNIVERSAIS[1]),
            ("cancelamento", CAPACIDADES_UNIVERSAIS[2]),
            *(_ABRASF_204_OUTRAS_OPERACOES if padrao == "ABRASF" else ()),
        ):
            ligada = _ABRASF_204_NO_FLUXO.get(operacao) if padrao == "ABRASF" else None
            celulas.append(
                _c(
                    documento,
                    capacidade,
                    Implementacao.NOT_STARTED,
                    Validacao.NONE,
                    Dependencia.CONTRATO_MUNICIPAL,
                    evidencia="docs/DEPENDENCIAS-DO-DONO.md",
                    nota=_NOTA_DRIVER_ESPECIFICO,
                    escopo=Escopo(padrao=padrao, versao=versao, operacao=operacao),
                )
                if ligada is None
                else _c(
                    documento,
                    capacidade,
                    Implementacao.IMPLEMENTED,
                    Validacao.TESTED_INTEGRATION,
                    Dependencia.CONTRATO_MUNICIPAL,
                    evidencia=_EVIDENCIA_ABRASF_OPERACOES.get(operacao, _EVIDENCIA_ABRASF_FLUXO),
                    nota=f"{ligada}; " + _NOTA_SEM_ENDPOINT,
                    escopo=Escopo(padrao=padrao, versao=versao, operacao=operacao),
                )
            )

    recebidas = (
        ("NF-e recebida", CAPACIDADES_UNIVERSAIS[3], "recebida"),
        ("CT-e recebido", CAPACIDADES_UNIVERSAIS[4], "recebida"),
        ("MDF-e distribuído", CAPACIDADES_UNIVERSAIS[5], "recebida"),
        ("NFS-e tomada", CAPACIDADES_UNIVERSAIS[6], "tomada"),
        ("documentos fiscais", CAPACIDADES_UNIVERSAIS[7], "recebida/tomada"),
        ("documentos fiscais", CAPACIDADES_UNIVERSAIS[8], "recebida/tomada"),
        ("documentos fiscais", CAPACIDADES_UNIVERSAIS[9], "recebida/tomada"),
    )
    #: Estado das células de recebidas já trabalhadas: (implementação, validação, dependência, evidência, nota).
    recebidas_trabalhadas = {
        CAPACIDADES_UNIVERSAIS[3]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CERTIFICADO_A1,
            "tests/test_recebidos_rotas.py",
            "POST /v2/recebidos/sincronizar (distNSU/consNSU do NFeDistribuicaoDFe, NT 2014.002 v1.40) grava "
            "resNFe, nfeProc, resEvento e procEventoNFe validados no XSD oficial, idempotente por NSU e por "
            "chave, isolado por tenant; manifestação (ciência, confirmação, desconhecimento, não realizada) "
            "ligada à nota recebida, ao RecepcaoEvento do AN; o resumo vira completo na mesma linha. "
            "Respostas sintéticas validadas no XSD; sem A1 real nem AN",
        ),
        CAPACIDADES_UNIVERSAIS[4]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CERTIFICADO_A1,
            "tests/test_recebidos_cte_rotas.py",
            "POST /v2/recebidos/sincronizar com modelo=cte e uf_autor (distNSU/consNSU do CTeDistribuicaoDFe do "
            "Ambiente Nacional, NT CT-e 2015.002 v1.00a, URL da Relação de Serviços Web do Portal do CT-e) grava "
            "cteProc, cteSimpProc, cteOSProc e procEventoCTe validados no XSD oficial, idempotente por NSU e por chave, "
            "isolado por tenant; o cancelamento muda a situação da mesma linha; detalhe com eventos, XML com "
            "ETag e DACTE (DACTE OS no modelo 67) pela mesma rota; manifestação do destinatário é 422 "
            "EVENTO_INEXISTENTE_NO_MODELO (o 610110 do tomador sai em /v2/recebidos/{chave}/eventos). Respostas sintéticas validadas no "
            "XSD; sem A1 real nem AN",
        ),
        CAPACIDADES_UNIVERSAIS[5]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CERTIFICADO_A1,
            "tests/test_recebidos_mdfe_rotas.py",
            "POST /v2/recebidos/sincronizar com modelo=mdfe (distNSU/consNSU do MDFeDistribuicaoDFe, NT MDF-e "
            "2015.002 v1.03) grava mdfeProc e procEventoMDFe validados no XSD oficial, idempotente por NSU e "
            "por chave, isolado por tenant; o cancelamento muda a situação da mesma linha; detalhe com eventos, "
            "XML e DAMDFE pela mesma rota; mesmo controle de NSU do /v1, que passa a alimentar a mesma visão. "
            "Respostas sintéticas validadas no XSD; sem A1 real nem AN",
        ),
        CAPACIDADES_UNIVERSAIS[7]: (
            Implementacao.IN_PROGRESS,
            Validacao.TESTED_INTEGRATION,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
            "tests/test_nfe_recebidos_integracao.py",
            "NF-e, MDF-e e CT-e (v2, regra comum em app.recebidos.distribuicao): NSU por tenant + interessado + "
            "ambiente, só para frente, lacunas por consNSU (docZip ilegível ou fora do XSD vira lacuna, sem "
            "travar o lote), espera de 1 h gravada (137 ou ultNSU=maxNSU; 656 na NF-e e no CT-e, 678 no MDF-e) "
            "que sobrevive a reinício e barra sem tocar o transporte. Na NF-e, pela rota POST "
            "/v2/recebidos/sincronizar: NSU 0 → 2 → 4 sem voltar, retomada após queda no meio do lote sem "
            "deixar nada, 137 e 656 barrando sem transporte e duas instâncias da aplicação ao mesmo tempo sem "
            "duplicata nem regresso; MDF-e e CT-e no serviço (tests/test_recebidos_mdfe.py, "
            "tests/test_recebidos_cte.py). Falta a NFS-e tomada via ADN, bloqueada pela D31 "
            "(docs/DEPENDENCIAS-DO-DONO.md): sem o corpo oficial de GET /contribuintes/DFe/{NSU} não há regra "
            "de NSU nem de espera para a NFS-e",
        ),
        CAPACIDADES_UNIVERSAIS[8]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_recebidos_webhook.py",
            "recebido.novo: um aviso por documento novo na visão por chave (NF-e, MDF-e e CT-e, também pelo /v1 do "
            "MDF-e), na mesma transação do lote; NSU repetido, reprocessamento, atualização da linha e "
            "segundo enfileiramento não avisam (chave do fato com modelo, ambiente, interessado e chave); corpo "
            "sem XML nem emitente; entrega assinada (padrão e legado) com retentativa e isolada por tenant",
        ),
        CAPACIDADES_UNIVERSAIS[9]: (
            Implementacao.IN_PROGRESS,
            Validacao.TESTED_INTEGRATION,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
            "tests/test_recebidos_rotas.py",
            "NF-e, MDF-e e CT-e: GET /v2/recebidos por cursor com filtros (período, emitente, situação, "
            "manifestação), detalhe com eventos, XML com ETag e DANFE/DAMDFE/DACTE/DACTE OS do recebido completo; "
            "resumo é 409 RECEBIDO_SEM_XML_COMPLETO. Falta a NFS-e tomada (modelo=nfse-nacional responde 501 "
            "MODELO_SEM_MOTOR), bloqueada pela D31 (docs/DEPENDENCIAS-DO-DONO.md): corpo oficial da distribuição "
            "do ADN",
        ),
        CAPACIDADES_UNIVERSAIS[6]: (
            Implementacao.NOT_STARTED,
            Validacao.NONE,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
            "tests/test_recebidos_rotas.py",
            "D31 (docs/DEPENDENCIAS-DO-DONO.md), do dono: Swagger oficial da API de contribuintes do ADN (o /docs "
            "exige certificado ICP-Brasil) ou documento oficial com o corpo de GET /contribuintes/DFe/{NSU}; o "
            "Manual dos Contribuintes v1.1 (sources/oficiais) só descreve parâmetros. Até lá /v2/recebidos "
            "responde 501 MODELO_SEM_MOTOR para modelo=nfse-nacional em toda rota (testes citados) e o cliente "
            "do ADN fica só no adapter. Pesquisa no REQ-19 do manifesto",
        ),
    }
    celulas.extend(
        _c(
            "Recebidas e tomadas",
            capacidade,
            *recebidas_trabalhadas.get(
                capacidade, (Implementacao.NOT_STARTED, Validacao.NONE, Dependencia.NONE, "", "")
            ),
            escopo=Escopo(identidade=tipo_documento, direcao=direcao),
        )
        for tipo_documento, capacidade, direcao in recebidas
    )

    celulas.extend(
        _celula_tributaria(regime, tributo)
        for regime in _REGIMES_TRIBUTARIOS
        for tributo in _TRIBUTOS_UNIVERSAIS
    )

    multiconsumidor = CAPACIDADES_UNIVERSAIS[11:25]
    #: E10, primeira fatia (ADR 0015). Cada promovida tem rota HTTP + PostgreSQL real e um teste que falha se o
    #: isolamento ou a regra forem removidos (mutações relatadas no PR).
    multiconsumidor_trabalhadas: dict[
        str, tuple[Implementacao, Validacao, Dependencia, str, str]
    ] = {
        CAPACIDADES_UNIVERSAIS[11]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores.py",
            "consumidores → tenants (tenants.consumidor_id) → empresas (CNPJ raiz) → estabelecimentos (CNPJ "
            "completo, FK composta com o tenant); GET /v1/consumidor/tenants/{id}/empresas/{id}/"
            "estabelecimentos/{id} percorre a hierarquia; só o dono altera, o vinculado lê",
        ),
        CAPACIDADES_UNIVERSAIS[12]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores.py",
            "credencial nbc_ guardada só como SHA-256, várias por consumidor (rotação sem janela), escopo por rota "
            "(leitura, tenants, vinculos, credenciais; lista vazia nega tudo), revogação, expiração, suspensão; "
            "chave de tenant e de consumidor não se substituem (401). Empresa com várias chaves (nome, escopos, prazo e "
            "revogação próprios) e troca da principal pelo dono, com sobreposição de até 15 min "
            "(tests/test_chaves_empresa.py); criação de empresa e de consumidor com Idempotency-Key "
            "(tests/test_criacao_idempotente.py)",
        ),
        CAPACIDADES_UNIVERSAIS[14]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores.py",
            "consumidor resolvido na autenticação: auditoria_eventos.consumidor_id em toda trilha (inclusive "
            "nfe.emitir pelo vinculado, tests/test_consumidores_vinculo.py) e GET /v1/consumidor/auditoria; "
            "GET /v1/consumidor/uso com requisições por dia, tenant e leitura/escrita (contador atômico)",
        ),
        CAPACIDADES_UNIVERSAIS[15]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_vinculo.py",
            "o tenant autoriza (POST /v1/me/vinculos, auditado) e o consumidor emite a própria credencial; dono e "
            "vinculado emitem NFS-e e NF-e no mesmo tenant com o mesmo A1 (1 linha no cofre) e o mesmo "
            "contador (DPS e numeracao_identidade), também em paralelo; vinculado não administra o tenant nem herda o "
            "escopo do dono; revogar mata a credencial",
        ),
        CAPACIDADES_UNIVERSAIS[16]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_migration_multiconsumidor.py",
            "0043 (expand): consumidor padrão de id fixo, tenants.consumidor_id NOT NULL DEFAULT padrão (só "
            "metadado), FK NOT VALID + VALIDATE; tenant anterior vira do padrão, insert antigo sem a coluna "
            "continua válido, downgrade preserva tenants e recusa com consumidor extra; POST /v1/tenants e chave "
            "de tenant inalterados (contrato aditivo). Contract (remover o DEFAULT) fica para migration futura",
        ),
        CAPACIDADES_UNIVERSAIS[17]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_isolamento.py",
            "toda leitura multiconsumidor filtra pelo consumidor no SQL (service.tenant_acessivel: dono ou "
            "vínculo ativo); chamadas de serviço com o consumidor B e ids de A não devolvem nada; foto das "
            "tabelas protegidas intacta após cada ataque",
        ),
        CAPACIDADES_UNIVERSAIS[18]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_isolamento.py",
            "inventário: toda rota multiconsumidor com identificador tem ataque (e entra no inventário BOLA); "
            "recurso de A e inexistente dão o mesmo 404 e o mesmo corpo, também com o tenant de B no caminho e o "
            "recurso de A no fim; listagens de B sem nenhum id de A. As rotas da empresa, inclusive as fora do OpenAPI, vêm "
            "do roteador: rota sem classe ou campo do pedido (caminho, query, cabeçalho e corpo) sem decisão reprova, e "
            "status, corpo e cabeçalhos são comparados (tests/test_seguranca_bola.py). Circuito do autorizador por empresa ("
            "tests/test_circuito_consulta_status.py)",
        ),
        CAPACIDADES_UNIVERSAIS[24]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_isolamento.py",
            "camadas DB e API: consumidores A e B em paralelo (clientes independentes) lendo o seu e atacando o "
            "do outro sem vazamento; dono e vinculado emitindo juntos no mesmo tenant sem duplicar número; "
            "contador de uso exato sob 20 requisições simultâneas. Cache, storage, filas, DLQ e logs têm células "
            "próprias (2ª fatia)",
        ),
        #: E10, segunda fatia (ADR 0015 §6 a 14, migration 0045). Redis e PostgreSQL reais.
        CAPACIDADES_UNIVERSAIS[13]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_cota.py",
            "cota por consumidor contada depois da autenticação (chave Redis com o id do consumidor), configurável "
            "em PATCH /v1/admin/consumidores/{id} e válida com o limitador global desligado; 429 do catálogo com "
            "Retry-After e X-RateLimit-*; vinculado conta na própria cota; prefixo de chave falsa não esgota a cota "
            "de ninguém; cota de emissão por tenant e consumidor. Webhook do consumidor (POST /v1/consumidor/webhook, "
            "segredo selado com AAD próprio) recebe só os avisos dos documentos que ele criou pelo vínculo ativo; o "
            "tenant recebe todos (tests/test_consumidores_webhook.py); consumidor suspenso não recebe. Entrega com prazo "
            "total, tentativa gravada antes da rede e duas simultâneas por tenant e por destino "
            "(tests/test_webhook_prazo_e_vagas.py)",
        ),
        CAPACIDADES_UNIVERSAIS[19]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_cota.py",
            "Redis real: A esgota a própria cota e B continua atendido; inventário do banco lógico do teste: toda "
            "chave de contador leva o id do consumidor ou do tenant, nenhuma é dividida entre A e B. Globais "
            "declaradas: cota do IP sem credencial, cache de CEP e CNPJ (dado público) e batimento do worker",
        ),
        CAPACIDADES_UNIVERSAIS[20]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_storage.py",
            "sem blob store: XML em coluna e PDF gerado na hora; inventário de toda rota de arquivo do OpenAPI; em "
            "cada download, o dono de B e o vinculado de B recebem para o arquivo de A o mesmo 404 do inexistente, "
            "o vinculado de A recebe exatamente o que o dono de A recebe, nenhuma linha de A muda; exportação em "
            "lote só do dono",
        ),
        CAPACIDADES_UNIVERSAIS[21]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_filas.py",
            "batch_jobs.consumidor_id; o worker processar_lote restaura consumidor e tenant do lote: faturas e trilha "
            "lote.processar ficam com quem criou, o contexto volta ao anterior, o lote e os documentos de B ficam "
            "intocados; entrega de webhook com destino por consumidor (tests/test_consumidores_webhook.py)",
        ),
        CAPACIDADES_UNIVERSAIS[22]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_filas.py",
            "dlq.consumidor_id de quem originou (contexto ou explícito; entrega esgotada vai com o dono do "
            "endpoint); replay pelo serviço e por POST /v1/admin/dlq/{id}/replay com consumidor_id: item de outro "
            "tenant ou de outro consumidor no mesmo tenant dá o mesmo 409 do inexistente, sem nada do item no corpo "
            "e sem tocar nenhum item",
        ),
        CAPACIDADES_UNIVERSAIS[23]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_consumidores_logs.py",
            "FiltroContexto põe consumidor_id e tenant_id em toda linha (requisição e worker); saída real de "
            "configurar_logging varrida durante as requisições de B, inclusive ataques: zero id, CNPJ, chave, "
            "prefixo ou segredo de A, zero chave, segredo de webhook, senha de certificado ou descrição da nota; "
            "linha de requisição com o molde da rota; SQL com parâmetros, httpx e access log fora do INFO",
        ),
    }
    celulas.extend(
        _c(
            "Multiconsumidor",
            capacidade,
            *multiconsumidor_trabalhadas.get(
                capacidade, (Implementacao.NOT_STARTED, Validacao.NONE, Dependencia.NONE, "", "")
            ),
            escopo=Escopo(consumidor="escopo universal"),
        )
        for capacidade in multiconsumidor
    )

    #: Capacidades de backend (V7 §10). Cada promovida tem rota ou comando real e um teste que falha se a regra
    #: sair (mutações relatadas no PR). Índice 25 = §10.1.
    backend_trabalhadas: dict[str, tuple[Implementacao, Validacao, Dependencia, str, str]] = {
        CAPACIDADES_UNIVERSAIS[25]: (
            Implementacao.IN_PROGRESS,
            Validacao.TESTED_INTEGRATION,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
            "tests/test_recebidos_rotas.py",
            "NF-e (DistDFe e manifestação), CT-e e MDF-e pela mesma rota: POST /v2/recebidos/sincronizar, GET "
            "/v2/recebidos e /v2/recebidos/{chave} (/xml e /pdf) e POST /v2/recebidos/{chave}/manifestacao "
            "(tests/test_recebidos_rotas.py, tests/test_recebidos_cte_rotas.py, "
            "tests/test_recebidos_mdfe_rotas.py); NSU contínuo sem lacuna e espera persistida "
            "(tests/test_recebidos_mdfe.py, tests/test_recebidos_cte.py); webhook recebido.novo "
            "(tests/test_recebidos_webhook.py). Falta a NFS-e tomada via ADN, BLOQUEADA pela D31 "
            "(docs/DEPENDENCIAS-DO-DONO.md): sem o Swagger oficial da API de contribuintes do ADN nem o corpo "
            "da resposta de GET /contribuintes/DFe/{NSU}, o motor não inventa contrato. Pesquisa em "
            "sources/oficiais/adn-distribuicao-2026-12-13/ e no REQ-19 do manifesto",
        ),
        CAPACIDADES_UNIVERSAIS[26]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_vendas.py",
            "POST /v2/vendas + POST /v2/vendas/{referencia}/pagamento-confirmado: regras gatilho → condição → ação "
            "da empresa (PUT /v1/me/regras-documento, versionadas, sem editor) decidem NF-e, NFC-e ou NFS-e; a "
            "mesma venda muda de modelo quando a regra muda, sem regra a venda espera. Emite pelo handler do "
            "POST /v2/{modelo}/documentos e do POST /v1/emissoes (numeração deles); idempotente por (tenant, "
            "referência) + hash do corpo, também com 4 requisições simultâneas (1 documento, 1 número); falha antes "
            "do documento desfaz a venda. SEFAZ simulada em processo",
        ),
        CAPACIDADES_UNIVERSAIS[27]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_preflight.py",
            "GET /v2/preflight (só leitura, não reserva número): ambiente, certificado, credenciamento, CSC, "
            "responsável técnico, cadastro municipal e série, cada um com situação, bloqueio, dependência e fonte. "
            "Credenciamento da NF-e por UF de CREDENCIAMENTO-UF-E-MUNICIPIOS.md (data/ufs-credenciamento.json): RJ, "
            "SE, RR, AL, AP, PA e PB como pendente_confirmacao_oficial, que bloqueia; SC e PA na NFC-e com D25/D26; "
            "NFS-e pela adesão de data/municipios-nfse.json e pela mesma decidir_rota da emissão",
        ),
        CAPACIDADES_UNIVERSAIS[28]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_capacidades.py",
            "GET /v1/capacidades (modelo, uf, ambiente): o estado de cada operação vem de "
            "data/capacidades.json, gerado de scripts/matriz.py (gerar_capacidades --check no gate), em "
            "implementado, dependencia_externa (com a dependência nomeada), nao_aplicavel (com a fonte), "
            "em_andamento e nao_iniciado; com uf e ambiente, os serviços do autorizador cadastrados em "
            "webservices_sefaz e o credenciamento da UF. A matriz ainda é agregada por UF e ambiente nas "
            "operações: o recorte vem do registro de serviços. O teste compara a resposta com a matriz, "
            "célula a célula",
        ),
        CAPACIDADES_UNIVERSAIS[29]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_rejeicoes.py",
            "GET /v1/rejeicoes e GET /v1/rejeicoes/{modelo}/{codigo}: código, mensagem literal, causa (condição "
            "da regra no Anexo I), ação e se repetir adianta, extraídos dos Anexos I oficiais de NF-e e NFC-e, "
            "CT-e e CT-e OS, MDF-e e NFS-e nacional, e das notas técnicas de CT-e e MDF-e (data/rejeicoes.json, SHA-256 de cada fonte conferido "
            "contra o manifesto; extrair_rejeicoes --check no gate). A orientação vai nas recusas do /v2 "
            "(documento, evento, inutilização) e na manifestação do destinatário. Fora, por falta de fonte "
            "oficial versionada: resultados cStat de CT-e e MDF-e (só rejeições), NFS-e municipal por padrão "
            "(cada prefeitura tem a sua tabela) e a orientação nas recusas de NFS-e, que chegam como "
            "MensagemSefin, em formato à parte",
        ),
        CAPACIDADES_UNIVERSAIS[30]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_previa_com_memoria.py",
            "POST /v1/tributario/simples/previa, POST /v1/tributario/simples/apuracao, POST "
            "/v1/tributario/regime/calcular e POST /v1/tributario/venda/calcular devolvem, em toda "
            "resposta, os passos da conta e o fundamento (no tributo pendente, motivo e fonte_faltante no "
            "lugar de zero), a versão da regra e as fontes com arquivo e SHA-256 conferidos contra o arquivo "
            "e o manifesto; o Simples traz também a vigência da tabela. POST /v1/tributario/calcular, "
            "POST /v1/tributario/simular e POST /v1/tax/simular também: passos ou memória, versão da regra e "
            "fonte com hash (MOC 7.0 para as 2 casas; LC 214/2025 no IBS/CBS) e, em fonte_faltante, o que não "
            "tem fonte oficial versionada (modo de arredondamento do ADR-009; alíquota de referência da "
            "calculadora RTC, sem hash). O inventário do teste exige a prova de toda rota de cálculo nova",
        ),
        CAPACIDADES_UNIVERSAIS[31]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_mcp.py",
            "llms.txt e docs/API.md gerados do OpenAPI (gerar_llms --check no gate) e servidos em GET "
            "/llms.txt e GET /api.md (tests/test_documentacao.py). POST /mcp (JSON-RPC 2.0 sobre HTTP, "
            "protocolo 2025-06-18 e 2025-03-26): cada ferramenta é uma requisição interna à API com a "
            "credencial do chamador, então escopo, isolamento entre consumidores, cota e limite de taxa são os "
            "da rota. 32 ferramentas: consulta (capacidades, rejeições, recebidos, andamento e eventos do "
            "documento v2, o que o motor não fechou em GET /v2/pendentes, contingência, lotes), PDF em base64 "
            "com o media type, prévia de tributos e, como escrita, emissão de NF-e, NFC-e, NFS-e nacional, "
            "NFS-e por POST /v1/emissoes (municipal), CT-e, CT-e OS, CT-e Simplificado e MDF-e, reconsulta, "
            "cancelamento, carta de correção, os demais eventos que a rota v2 de cada modelo transmite "
            "(registrar_evento), inutilização e recebidos. tools/list mostra só o que "
            "os escopos da credencial alcançam e tools/call fora do escopo para no MCP. A escrita tem duas "
            "etapas (token de uso único, 5 minutos, amarrado à credencial e aos argumentos no Redis), é "
            "idempotente pela chave da rota e entra na trilha de auditoria encadeada com tenant e consumidor; "
            "isolamento entre consumidores provado ferramenta a ferramenta (tests/test_mcp_operacional.py)."
            " Ferramenta sem linha na tabela reprova. Contrato versionado em "
            "docs/MCP-CONTRATO.json (gerar_contrato_mcp --check no gate). Sem SSE, sessão nem lote",
        ),
        CAPACIDADES_UNIVERSAIS[32]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_detectar_nt.py",
            'scripts/detectar_nt.py lê as páginas "Documentos" salvas do portal SVRS dos dez documentos (NF-e, '
            "NFC-e, CT-e, MDF-e, BP-e, NF3e, NFCom, NFAg, NFGás e DC-e, registradas no manifesto com SHA-256) e "
            "separa NT, Informe Técnico e pacote de schemas que o manifesto não tem: identificador nunca citado "
            "(NOVA) ou versão maior que a conhecida para o mesmo documento e categoria (VERSAO_NOVA, com as "
            "versões do repositório). Registra em docs/BACKLOG-NT.yaml arquivo, versão, página, URL e SHA-256 "
            "dela, ABERTO e regra_ativada falso; nunca altera manifesto, data/ nem app/ (impressão digital da "
            "árvore). Fluxo inteiro sobre as dez páginas reais: idempotente, página malformada recusada com "
            "saída 1 sem apagar o resto, backlog versionado em dia. Limites: manuais, tabelas e apresentações "
            "em PDF ficam de fora; sem agendamento nem rede, a execução é por comando sobre página baixada",
        ),
        CAPACIDADES_UNIVERSAIS[33]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_exportacao_delegacao.py",
            "Acesso delegado do contador = vínculo de consumidor com delegacao (documentos, direções, janela) e "
            "expira_em (ADR 0025): só leitura e exportacao (API e CHECK no banco), só as rotas /v1/exportacoes "
            "(varredura de todas as rotas com chave de tenant dá 403), revogação e prazo cortam na hora, inclusive "
            "a exportação em curso; concessão, uso e revogação na trilha. POST /v1/exportacoes por período, "
            "documento, direção (emitidos e recebidos) e situação, processado pela fila do worker com trava com "
            "dono, progresso, repetição idempotente (também concorrente), coleta retomável e limite por tenant; "
            "ZIP em fluxo (pico de memória de 240 XML no nível do de 60) guardado em partes no PostgreSQL, nomes "
            "seguros, manifesto.json com SHA-256 de cada XML, contagem conferível e situação (autorizado, "
            "cancelado, denegado, rejeitado, pendente) com eventos; XML byte a byte; download em fluxo, sem "
            "endereço adivinhável, expiração com 410. Isolamento entre tenants e delegados em leitura, download, "
            "fila, armazenamento e log. Limite: a montagem do ZIP recomeça do zero se o worker cair no meio",
        ),
        CAPACIDADES_UNIVERSAIS[34]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CSRT,
            "tests/test_responsavel_tecnico.py",
            "infRespTec (PUT /v1/me/responsavel-tecnico, só o dono) em todo documento do tenant que configurou: "
            "NF-e/NFC-e (v1, v2, /v1/nfe/gerar, /v1/nfce/gerar e contingência off-line e EPEC), CT-e, CT-e OS e "
            "MDF-e (geração, transmissão, SVC e off-line), validado no XSD com e sem o grupo. CSRT por UF no cofre "
            "(AES-256-GCM, AAD tenant+UF+idCSRT), até 5 por UF também sob concorrência, nunca devolvido nem "
            "logado; hashCSRT = base64(SHA-1(CSRT+chave)) na NF-e/NFC-e, conferido no exemplo do §2.4 da NT "
            "2018.005 v1.52. CT-e e MDF-e levam só CNPJ, contato, e-mail e telefone e não abrem o cofre: o XSD "
            'deles diz do hashCSRT "(Implementação em futura NT)" (tests/test_responsavel_tecnico_transportes.py '
            "trava o trecho). O v2 de CT-e, CT-e OS, CT-e Simplificado e MDF-e passa pelo mesmo fluxo. Dados reais do "
            "dono: D23 (contato), D24 (CSRT do PR), D25/D26 (SC/PA)",
        ),
    }
    celulas.extend(
        _c(
            "Capacidades de backend (V7 §10)",
            capacidade,
            *backend_trabalhadas.get(
                capacidade, (Implementacao.NOT_STARTED, Validacao.NONE, Dependencia.NONE, "", "")
            ),
            escopo=Escopo(requisito=f"V7 §10.{numero}"),
        )
        for numero, capacidade in enumerate(CAPACIDADES_UNIVERSAIS[25:], start=1)
    )
    return tuple(celulas)


CELULAS_UNIVERSAIS = _celulas_universais()

# -- Integra Contador (Emenda 02 §2) -----------------------------------------------------------------------

_DIR_INTEGRA = "sources/oficiais/integra-contador-2026-12-13/"
#: Fonte citada em todas as células do domínio: o catálogo oficial baixado (existência conferida em `validar()`).
_FONTE_INTEGRA = _DIR_INTEGRA + "doc-catalogo-de-servicos.html"
_PRECO_POR_CAPACIDADE = {
    "leitura": "faixa de preço da Loja: Consulta",
    "geração de guia": "faixa de preço da Loja: Emissão",
    "transmissão": "faixa de preço da Loja: Declaração",
    "apoio": "caminho /Apoiar ou /Monitorar, não bilhetado (F-IC-CODIGOS-RETORNO)",
}
#: Capacidades por serviço, na ordem em que as células são geradas (o conector comum é uma célula à parte).
_CAPACIDADES_POR_SERVICO = ("leitura", "geração de guia", "transmissão", "apoio")
_NOTA_INTEGRA_BASE = (
    "nenhuma chamada foi feita: a especificação foi lida das páginas oficiais baixadas (F-IC-DOC-PAGINAS-20261213) "
    "e nada roda sem contrato, credencial e e-CNPJ do dono (D30 e D33 a D38)"
)


@dataclass(frozen=True)
class _ServicoIntegra:
    """Um sistema (`idSistema`) do catálogo do Integra Contador e os `idServico` por tipo de caminho."""

    secao: str
    solucao: str
    sistema: str
    procuracao: str
    leitura: tuple[str, ...] = ()
    guia: tuple[str, ...] = ()
    transmissao: tuple[str, ...] = ()
    #: Tipos Apoiar e Monitorar do catálogo (autenticação do procurador, protocolo, indicadores).
    apoio: tuple[str, ...] = ()
    #: `False` = o catálogo lista os serviços, mas não há página de especificação publicada.
    publicado: bool = True
    obs: str = ""
    #: Só para `publicado=False`: o documento oficial que falta para escrever o código sem inventar.
    documento_faltante: str = ""
    #: `publicado=False` com página de especificação: o que falta é o Catálogo de Serviços listar o serviço.
    pagina_sem_catalogo: bool = False


_SERVICOS_INTEGRA: tuple[_ServicoIntegra, ...] = (
    _ServicoIntegra(
        "2.1",
        "Integra-SN",
        "PGDASD",
        "00146 (PGDAS-D a partir de 01/2018)",
        leitura=("CONSDECLARACAO13", "CONSULTIMADECREC14", "CONSDECREC15", "CONSEXTRATO16"),
        guia=("GERARDAS12", "GERARDASCOBRANCA17", "GERARDASPROCESSO18", "GERARDASAVULSO19"),
        transmissao=("TRANSDECLARACAO11",),
        obs=(
            "a saída de TRANSDECLARACAO11 traz valoresDevidos por código de tributo, base da conferência com a "
            "prévia; o domínio de tributos tem IRPJ, CSLL, COFINS, PIS, INSS/CPP, ICMS, IPI e ISS, sem IBS nem CBS; "
            "folhasSalario obrigatório para PA posterior a 10/2026 (changelog de 2026-11-03); os DAS 17, 18 e 19 "
            "não constam da lista de funcionalidades por faixa da Loja"
        ),
    ),
    _ServicoIntegra(
        "2.1",
        "Integra-SN",
        "DEFIS",
        "00146 (PGDAS-D a partir de 01/2018)",
        leitura=("CONSDECLARACAO142", "CONSULTIMADECREC143", "CONSDECREC144"),
        transmissao=("TRANSDECLARACAO141",),
    ),
    _ServicoIntegra(
        "2.1",
        "Integra-SN",
        "REGIMEAPURACAO",
        "00060 (Opção pelo Regime de Apuração de Receitas)",
        leitura=("CONSULTARANOSCALENDARIOS102", "CONSULTAROPCAOREGIME103", "CONSULTARRESOLUCAO104"),
        transmissao=("EFETUAROPCAOREGIME101",),
        obs=(
            "a Receita informa que a partir de 2027 só há regime de competência (F-PGDASD-REFORMA-FAZENDA-20261113): "
            "o serviço de opção pelo regime de caixa pode perder o uso, sem aviso na documentação"
        ),
    ),
    _ServicoIntegra(
        "2.2",
        "Integra-MEI",
        "PGMEI",
        "n/a",
        leitura=("DIVIDAATIVA24",),
        guia=("GERARDASPDF21", "GERARDASCODBARRA22", "ATUBENEFICIO23"),
        obs="ATUBENEFICIO23 (atualizar benefício) é do tipo Emitir no catálogo",
    ),
    _ServicoIntegra(
        "2.2",
        "Integra-MEI",
        "CCMEI",
        "n/a",
        leitura=("DADOSCCMEI122", "CCMEISITCADASTRAL123"),
        guia=("EMITIRCCMEI121",),
    ),
    _ServicoIntegra(
        "2.2",
        "Integra-MEI",
        "DASNSIMEI",
        "n/a para a transmissão; 00229 (Consulta Declaração do MEI) para consulta e DAS de excesso",
        leitura=("CONSULTIMADECREC152",),
        guia=("GERARDASEXCESSO153",),
        transmissao=("TRANSDECLARACAO151",),
    ),
    _ServicoIntegra(
        "2.3",
        "Integra-Procurações",
        "PROCURACOES",
        "n/a",
        leitura=("OBTERPROCURACAO41",),
        obs=(
            "devolve, para um par outorgante e outorgado, a data de expiração e a lista de sistemas (nomes do "
            "e-CAC) de cada procuração; o vínculo com o serviço do Integra é a tabela Serviços x Procuração "
            "(F-IC-SERVICOS-X-PROCURACOES). Fecha a D30 só depois de haver contrato"
        ),
    ),
    _ServicoIntegra(
        "2.3",
        "Integra-Contador-Gerenciador",
        "AUTENTICAPROCURADOR",
        "n/a",
        apoio=("ENVIOXMLASSINADO81",),
        obs=(
            "envia o termo de autorização XML assinado pelo procurador (A1 ou A3, XMLDSig) por /Apoiar e devolve o "
            "token do cabeçalho autenticar_procurador_token, válido até a meia-noite do dia seguinte; "
            "EXPIRARAUTORIZACAO82 foi descontinuado em 01/04/2024"
        ),
    ),
    _ServicoIntegra(
        "2.4",
        "Integra-SITFIS",
        "SITFIS",
        "00002 (Situação Fiscal do Contribuinte)",
        guia=("RELATORIOSITFIS92",),
        apoio=("SOLICITARPROTOCOLO91",),
        obs=(
            "SOLICITARPROTOCOLO91 é do tipo Apoiar (não bilhetado pela regra dos códigos de retorno, mas a Loja o "
            "lista em Emissão: confirmar com o Serpro); o relatório é assíncrono (202 com tempoEspera)"
        ),
    ),
    _ServicoIntegra(
        "2.4",
        "Integra-Sicalc",
        "SICALC",
        "n/a",
        guia=("CONSOLIDARGERARDARF51", "GERARDARFCODBARRA53"),
        apoio=("CONSULTAAPOIORECEITAS52",),
        obs="CONSULTAAPOIORECEITAS52 é do tipo Apoiar (consulta de receitas)",
    ),
    _ServicoIntegra(
        "2.4",
        "Integra-Sicalc",
        "SICALC",
        "n/a",
        leitura=("CONSOLIDAR54",),
        publicado=False,
        obs=(
            "consta do catálogo desde 15/10/2026 e da lista de funcionalidades da Loja (consolidação do débito sem "
            "emitir o DARF), mas sem página de especificação"
        ),
        documento_faltante=(
            "página de serviço do SICALC CONSOLIDAR54 no API Center do Integra Contador "
            "(pt/solucoes/integra-sicalc/sicalc/servicos/), com Dados de Entrada, Dados de Saída e exemplo de "
            "retorno"
        ),
    ),
    _ServicoIntegra(
        "2.4",
        "Integra-Pagamento",
        "PAGTOWEB",
        "00004 (Pagamentos - Comprovante de Arrecadação)",
        leitura=("PAGAMENTOS71", "CONTACONSDOCARRPG73"),
        guia=("COMPARRECADACAO72",),
    ),
    _ServicoIntegra(
        "2.5",
        "Integra-CaixaPostal",
        "CAIXAPOSTAL",
        "00006 (Caixa Postal - Mensagens)",
        leitura=("MSGCONTRIBUINTE61", "MSGDETALHAMENTO62"),
        apoio=("INNOVAMSG63",),
        obs=(
            "INNOVAMSG63 (indicador de novas mensagens) é do tipo Monitorar, não bilhetado: é o gatilho para o "
            "webhook do motor por consulta periódica, porque a plataforma não empurra aviso; MSGDETALHAMENTO62 "
            "registra a ciência da intimação (efeito legal): exige confirmar_ciencia=true"
        ),
    ),
    _ServicoIntegra(
        "2.5",
        "Integra-CaixaPostal",
        "CAIXAPOSTAL",
        "não consta da tabela Serviços x Procuração",
        leitura=("QTQMSG64", "ANEXOSMSG65", "URLANEXOMSG66"),
        publicado=False,
        pagina_sem_catalogo=True,
        obs=(
            "têm página de especificação (liberação em 31/10/2026), mas as páginas não dizem o tipo de caminho nem a "
            "procuração; o simulador as atende, e fora da simulação o motor recusa sem chamar"
        ),
        documento_faltante=(
            "Catálogo de Serviços do Integra Contador (doc-catalogo-de-servicos) atualizado, com as linhas de "
            "QTQMSG64, ANEXOSMSG65 e URLANEXOMSG66 (tipo de caminho e sequencial), e a linha delas na tabela "
            "Serviços x Procuração (pt/solucoes/integra-caixapostal/caixapostal/servicos/)"
        ),
    ),
    _ServicoIntegra(
        "2.5",
        "Integra-CaixaPostal",
        "DTE",
        "00050 (Termo de Opção pelo Domicílio Tributário Eletrônico)",
        leitura=("CONSULTASITUACAODTE111",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-DCTFWeb",
        "DCTFWEB",
        "00103 (Acessar o sistema DCTFWeb)",
        leitura=("CONSRECIBO32", "CONSDECCOMPLETA33", "CONSXMLDECLARACAO38"),
        guia=("GERARGUIA31", "GERARGUIAANDAMENTO313"),
        transmissao=("TRANSDECLARACAO310",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-DCTFWeb",
        "DCTFWEB",
        "00103 (Acessar o sistema DCTFWeb)",
        leitura=("CONSRELCREDITO34", "CONSRELDEBITO35", "CONSNOTIFMAED37"),
        guia=(
            "GERARGUIAMAED36",
            "APLVINCULACAO39",
            "GERARGUIACOMABATIMENTO311",
            "EDITARVALORSUSPENSO312",
        ),
        publicado=False,
        obs="listados no catálogo sem data de implantação e sem página de especificação",
        documento_faltante=(
            "páginas de serviço da DCTFWEB CONSRELCREDITO34, CONSRELDEBITO35, GERARGUIAMAED36, CONSNOTIFMAED37, "
            "APLVINCULACAO39, GERARGUIACOMABATIMENTO311 e EDITARVALORSUSPENSO312 no API Center do Integra "
            "Contador (pt/solucoes/integra-dctfweb/dctfweb/servicos/), com Dados de Entrada e Dados de Saída"
        ),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-DCTFWeb",
        "MIT",
        "não consta da tabela Serviços x Procuração",
        leitura=("CONSAPURACAO316", "LISTAAPURACOES317"),
        transmissao=("ENCAPURACAO314",),
        apoio=("SITUACAOENC315",),
        obs="SITUACAOENC315 (situação do encerramento) é do tipo Apoiar, gratuito segundo a página do serviço",
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Parcelamentos",
        "PARCSN",
        "00076 e 00188",
        leitura=("PEDIDOSPARC163", "OBTERPARC164", "DETPAGTOPARC165", "PARCELASPARAGERAR162"),
        guia=("GERARDAS161",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Parcelamentos",
        "PARCSN-ESP",
        "00125 (Parcelamento Especial Simples Nacional)",
        leitura=("PEDIDOSPARC173", "OBTERPARC174", "DETPAGTOPARC175", "PARCELASPARAGERAR172"),
        guia=("GERARDAS171",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Parcelamentos",
        "PERTSN",
        "00149 (PERT-SN)",
        leitura=("PEDIDOSPARC183", "OBTERPARC184", "DETPAGTOPARC185", "PARCELASPARAGERAR182"),
        guia=("GERARDAS181",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Parcelamentos",
        "RELPSN",
        "00210 (RELP, LC 193/2022)",
        leitura=("PEDIDOSPARC193", "OBTERPARC194", "DETPAGTOPARC195", "PARCELASPARAGERAR192"),
        guia=("GERARDAS191",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Parcelamentos",
        "PARCMEI",
        "00134 (Parcelamento MEI)",
        leitura=("PEDIDOSPARC203", "OBTERPARC204", "DETPAGTOPARC205", "PARCELASPARAGERAR202"),
        guia=("GERARDAS201",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Parcelamentos",
        "PARCMEI-ESP",
        "00133 (Parcelamento Especial MEI)",
        leitura=("PEDIDOSPARC213", "OBTERPARC214", "DETPAGTOPARC215", "PARCELASPARAGERAR212"),
        guia=("GERARDAS211",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Parcelamentos",
        "PERTMEI",
        "00152 (PERT-MEI)",
        leitura=("PEDIDOSPARC223", "OBTERPARC224", "DETPAGTOPARC225", "PARCELASPARAGERAR222"),
        guia=("GERARDAS221",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Parcelamentos",
        "RELPMEI",
        "00209 (RELP MEI, LC 193/2022)",
        leitura=("PEDIDOSPARC233", "OBTERPARC234", "DETPAGTOPARC235", "PARCELASPARAGERAR232"),
        guia=("GERARDAS231",),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Parcelamentos",
        "PARC-PAEX e PARC-SIPADE",
        "n/a",
        leitura=(
            "OBTEREXTRATOPDF171",
            "OBTEREXTRATOJSON172",
            "OBTEREXTRATOPDF181",
            "OBTEREXTRATOJSON182",
        ),
        guia=("EMITIRDOCARRECADACAO173", "EMITIRDOCARRECADACAO183"),
        publicado=False,
        obs="listados no catálogo sem data de implantação e sem página de especificação",
        documento_faltante=(
            "páginas de solução PARC-PAEX e PARC-SIPADE (pt/solucoes/integra-parcelamento/) com os serviços "
            "OBTEREXTRATOPDF/JSON e EMITIRDOCARRECADACAO, Dados de Entrada, Dados de Saída e mensagens"
        ),
    ),
    _ServicoIntegra(
        "2.3",
        "Integra-Contador-Gerenciador",
        "EVENTOSATUALIZACAO",
        "sim (nota 1 da tabela Serviços x Procuração, sem código)",
        apoio=("SOLICEVENTOSPF131", "SOLICEVENTOSPJ132", "OBTEREVENTOSPF133", "OBTEREVENTOSPJ134"),
        publicado=False,
        obs=(
            "Monitorar no catálogo desde 01/04/2024; o arquivo de páginas só tem o cabeçalho do sistema na página "
            "do gerenciador e os cenários da demonstração"
        ),
        documento_faltante=(
            "páginas de serviço do EVENTOSATUALIZACAO (pt/solucoes/integra-contador-gerenciador/"
            "eventosatualizacao/servicos/) e o catálogo de eventos citado na descrição, com Dados de Entrada e "
            "Dados de Saída"
        ),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-Redesim",
        "PNRCONTADOR",
        "n/a",
        leitura=("CONSVINCULOS261", "CONSRENUNCIA263", "SITSOLICRENUNCIA265"),
        guia=("COMPRENUNCIA264",),
        transmissao=("SOLICRENUNCIA262",),
        publicado=False,
        obs="a página da solução Integra-RedeSim só cita o sistema (Meus Clientes - Profissional Contábil)",
        documento_faltante=(
            "páginas de serviço do PNRCONTADOR (pt/solucoes/integra-redesim/pnrcontador/servicos/), com Dados "
            "de Entrada, Dados de Saída e mensagens"
        ),
    ),
    _ServicoIntegra(
        "2.6",
        "Integra-e-Processo",
        "EPROCESSO",
        "00051 (Processos Digitais (e-Processo))",
        leitura=("CONSPROCPORINTER271", "OBTLISTDOCSPROC272", "OBTDOCPROC273", "CONSCOMUNINTIM274"),
        publicado=False,
        obs="no catálogo e na tabela de procurações, sem página de solução no arquivo de páginas",
        documento_faltante=(
            "páginas de solução e de serviço do EPROCESSO (pt/solucoes/integra-eprocesso/), com Dados de "
            "Entrada, Dados de Saída e mensagens"
        ),
    ),
)


#: Conector do lote de 2026-12-15 (ADR 0042): (idSistema, capacidade) implementado e testado contra o simulador em
#: processo (`app/integra_contador/`), com a evidência. Nenhuma chamada real: a dependência segue CONTRATO_SERPRO.
_EVIDENCIA_INTEGRA_ROTAS = "tests/test_integra_contador_rotas.py"
_SEM_CHAMADA_REAL = (
    "nenhuma chamada real foi feita: TESTED_INTEGRATION é contra o simulador em processo "
    "(app/integra_contador/simulador.py), fiel às páginas oficiais baixadas (F-IC-DOC-PAGINAS-20261213); a "
    "chamada real exige contrato, credencial, e-CNPJ do contratante e procuração (D33 a D36)"
)
_EVIDENCIA_INTEGRA_SERVICOS = "tests/test_integra_contador_servicos.py"
_IMPLEMENTADOS_INTEGRA: dict[tuple[str, str], str] = {
    ("PGDASD", "leitura"): (
        "GET /v1/integra-contador/pgdasd/declaracoes (índice por ano ou período), /declaracoes/ultima, "
        "/declaracoes/{numero} e /das/{numero}/extrato, com o `dados` oficial e o sha256 da resposta; leitura "
        "repete 429/500/503/504 e queda com espera e para"
    ),
    ("PGDASD", "geração de guia"): (
        "POST /v1/integra-contador/pgdasd/das (mensal, cobrança, processo e avulso) com Idempotency-Key, "
        "operação gravada antes da chamada e prova (corpo e sha256); resposta perdida fica indeterminada e só a "
        "consulta do índice do período decide (POST /v1/integra-contador/operacoes/{id}/reconciliar); o DAS de "
        "processo não tem consulta por período e fica indeterminado para conferência manual"
    ),
    ("PGDASD", "transmissão"): (
        "POST /v1/integra-contador/pgdasd/declaracoes (original e retificadora, tipo conferido contra o índice "
        "do período antes de enviar) com confirmação explícita do CNPJ e do período, Idempotency-Key, "
        "indicadorComparacao sempre ligado e valoresParaComparacao pela apuração segregada do Simples (uma parcela por "
        "receita e qualificação, com as atividades 2 e 5 tributo a tributo; reproduz os valores calculados do exemplo "
        "oficial da MSG_ISN_035) ou informados. PENDENTE de confirmação no PGDAS-D: arredondamento de duas receitas da "
        "mesma atividade com a mesma qualificação (o exemplo oficial só prova por atividade), a lista de qualificações "
        "que a MSG_ISN_032 aceita por atividade e tributo (não publicada), se o id 11 é obrigatório na atividade com "
        "retenção e se o tributo retirado entra zerado na comparação. Exige `previa.sublimite_excedido`. `idDeclaracao` só conclui com 17 dígitos, a forma do "
        "`numeroDeclaracao`; a página da entrega não afirma que são o mesmo número, só o exemplo mostra (M066); resposta "
        "perdida = indeterminada, reconciliada pela consulta e nunca reenviada às cegas; em produção, desligada "
        "por padrão (INTEGRA_CONTADOR_TRANSMISSAO_HABILITADA) e só com a autorização escrita do dono (D38); "
        "POST /declaracoes/calculo devolve os valores da Receita sem transmitir"
    ),
    ("REGIMEAPURACAO", "leitura"): (
        "POST /v1/integra-contador/consultas (CONSULTARANOSCALENDARIOS102 sem dados, CONSULTAROPCAOREGIME103 e "
        "CONSULTARRESOLUCAO104 por anoCalendario), com preflight de procuração (00060) e o `dados` oficial"
    ),
    ("REGIMEAPURACAO", "transmissão"): (
        "POST /v1/integra-contador/transmissoes com EFETUAROPCAOREGIME101 (anoOpcao, tipoRegime, "
        "descritivoRegime coerente — MSG_ISN_053 recusada antes de gastar — e deAcordoResolucao=true), "
        "confirmação do CNPJ e do ano, Idempotency-Key e prova; resposta perdida reconciliada pela opção do ano "
        "(CONSULTAROPCAOREGIME103, dataHoraOpcao novo = concluída); em produção desligada por padrão (D38)"
    ),
    ("DEFIS", "leitura"): (
        "POST /v1/integra-contador/consultas (CONSDECLARACAO142 com dados vazio — MSG_0043 —, "
        "CONSULTIMADECREC143 por ano e CONSDECREC144 por idDefis em texto de 15 dígitos)"
    ),
    ("DEFIS", "transmissão"): (
        "POST /v1/integra-contador/transmissoes com TRANSDECLARACAO141 (objeto completo da página: empresa, "
        "sócios, estabelecimentos, informação opcional, situação especial e não optante, valores com 2 casas, "
        "inatividade obrigatória antes de 2025), confirmação, Idempotency-Key e prova; resposta perdida "
        "reconciliada pelo idDefis novo do ano em CONSDECLARACAO142, com o recibo lido em CONSDECREC144"
    ),
    ("PROCURACOES", "leitura"): (
        "preflight automático antes de cada serviço com procuração (outorgante = contribuinte, outorgado = autor): "
        "sistema do e-CAC da tabela Serviços x Procuração e dtexpiracao vigente; sem procuração, nada é enviado "
        "ao serviço (o 403 é cobrado); procuração confirmada guardada em memória por 1 hora; consulta direta "
        "em POST /v1/integra-contador/consultas"
    ),
    ("PGMEI", "leitura"): (
        "POST /v1/integra-contador/consultas com DIVIDAATIVA24 (anoCalendario em texto, como a página)"
    ),
    ("PGMEI", "geração de guia"): (
        "POST /v1/integra-contador/emissoes com GERARDASPDF21 e GERARDASCODBARRA22 (periodoApuracao e "
        "dataConsolidacao), Idempotency-Key, os dois travando juntos no período; o PGMEI não tem consulta do DAS "
        "emitido, então resposta perdida só sai pela decisão de quem opera; ATUBENEFICIO23 muda a apuração e vai "
        "por POST /v1/integra-contador/transmissoes, com confirmação do ano"
    ),
    ("CCMEI", "leitura"): (
        "POST /v1/integra-contador/consultas com DADOSCCMEI122 (CNPJ) e CCMEISITCADASTRAL123 (contribuinte CPF, "
        "CRT-5010)"
    ),
    ("CCMEI", "geração de guia"): (
        "POST /v1/integra-contador/emissoes com EMITIRCCMEI121 (sem parâmetro), Idempotency-Key e prova"
    ),
    ("DASNSIMEI", "leitura"): (
        "POST /v1/integra-contador/consultas com CONSULTIMADECREC152 (cnpjCompleto do envelope e ano); a página "
        "avisa que a funcionalidade ainda não está disponível para contratação"
    ),
    ("DASNSIMEI", "geração de guia"): (
        "POST /v1/integra-contador/emissoes com GERARDASEXCESSO153 (Aviso 33101 sem estouro); sem consulta do DAS "
        "emitido, resposta perdida só sai pela decisão de quem opera"
    ),
    ("DASNSIMEI", "transmissão"): (
        "POST /v1/integra-contador/transmissoes com TRANSDECLARACAO151 (receitas com 2 casas até 99999999.99 e "
        "indicadorEmpregado), confirmação, Idempotency-Key e prova; resposta perdida reconciliada pelo "
        "idDeclaracao novo do ano em CONSULTIMADECREC152; em produção desligada por padrão (D38)"
    ),
    ("PAGTOWEB", "leitura"): (
        "POST /v1/integra-contador/consultas com PAGAMENTOS71 (filtros combináveis da página, tamanhoDaPagina até "
        "100) e CONTACONSDOCARRPG73 (quantidade)"
    ),
    ("PAGTOWEB", "geração de guia"): (
        "POST /v1/integra-contador/emissoes com COMPARRECADACAO72 (numeroDocumento até 17), Idempotency-Key e "
        "prova"
    ),
    ("SICALC", "geração de guia"): (
        "POST /v1/integra-contador/emissoes com CONSOLIDARGERARDARF51 e GERARDARFCODBARRA53 (campos da página, "
        "códigos em texto como nos exemplos, cota e vencimento exclusivos); sem consulta do DARF emitido, um DARF "
        "sem desfecho trava os outros do contribuinte até a decisão de quem opera"
    ),
    ("SICALC", "apoio"): (
        "POST /v1/integra-contador/consultas com CONSULTAAPOIORECEITAS52 (o que a receita exige; 404 = receita "
        "inexistente), não bilhetado"
    ),
    ("SITFIS", "apoio"): (
        "POST /v1/integra-contador/consultas com SOLICITARPROTOCOLO91 (dados vazio; 304 com o protocolo em cache "
        "no etag, devolvido em `cabecalhos`)"
    ),
    ("SITFIS", "geração de guia"): (
        "POST /v1/integra-contador/consultas com RELATORIOSITFIS92 (protocoloRelatorio): 202 e 204 devolvem "
        "`http_status` e a espera; o relatório não muda a Receita, então a resposta perdida é falha de rede "
        "(INTEGRA_CONTADOR_INACESSIVEL), sem operação a reconciliar"
    ),
    ("CAIXAPOSTAL", "leitura"): (
        "POST /v1/integra-contador/consultas com MSGCONTRIBUINTE61 (50 por página pelo ponteiro de 24 dígitos, "
        "filtros de leitura, favorita e CNPJ; página não-inicial exige o ponteiro) e MSGDETALHAMENTO62, que "
        "registra a ciência da intimação (efeito legal, abre prazo): exige `confirmar_ciencia=true` no corpo, "
        "recusa antes de qualquer chamada sem ele, e a trilha grava o pedido antes e o desfecho depois com quem "
        "confirmou; contribuinte CPF ou CNPJ"
    ),
    ("CAIXAPOSTAL", "apoio"): (
        "POST /v1/integra-contador/consultas com INNOVAMSG63 (/Monitorar, dados vazio, não bilhetado): "
        "indicadorMensagensNovas 0, 1 ou 2"
    ),
    ("DTE", "leitura"): (
        "POST /v1/integra-contador/consultas com CONSULTASITUACAODTE111 (dados vazio; só contribuinte CNPJ, como "
        "diz a página do sistema, embora o exemplo traga tipo 1): indicadorEnquadramento de -2 a 2"
    ),
    ("DCTFWEB", "leitura"): (
        "POST /v1/integra-contador/consultas com CONSRECIBO32, CONSDECCOMPLETA33 e CONSXMLDECLARACAO38 "
        "(categoria pelo nome ou número do domínio; mesPA exceto 13º, diaPA só na 45, cnoAfericao só na 44, "
        "numProcReclamatoria só na 46); com a declaração mais recente em andamento a Receita devolve MG10 e pede "
        "o numeroReciboEntrega; contribuinte CPF ou CNPJ"
    ),
    ("DCTFWEB", "geração de guia"): (
        "POST /v1/integra-contador/emissoes com GERARGUIA31 (declaração ativa; DataAcolhimentoProposta inteiro "
        "AAAAMMDD e idsSistemaOrigem do domínio 1, 5, 6, 7 e 8) e GERARGUIAANDAMENTO313 (em andamento), "
        "Idempotency-Key, os dois travando juntos no período; nenhum serviço publicado lista as guias emitidas, "
        "então resposta perdida só sai pela decisão de quem opera"
    ),
    ("DCTFWEB", "transmissão"): (
        "POST /v1/integra-contador/transmissoes com TRANSDECLARACAO310: o XML do CONSXMLDECLARACAO38 volta "
        "assinado por quem pede (o motor não assina nem usa certificado; só confere base64, XML sem DTD, "
        "ConteudoDeclaracao e Signature), confirmação do CNPJ e do período (AAAAMM, ou AAAA no 13º), "
        "Idempotency-Key e prova (NumeroRecibo); a Receita recusa a segunda (TRANS11); resposta perdida "
        "reconciliada pelo recibo da declaração mais recente (MG10 ou RELAT00 antes, PDF do recibo depois: "
        "declaração ativa) e, sem essa prova, nenhuma outra transmissão do período sai; em produção desligada "
        "por padrão (D38). Fora: categoria 44 (a tabela não traz cnoAfericao) e 50 e 51 (a rota de transmissão "
        "só aceita CNPJ)"
    ),
    ("MIT", "leitura"): (
        "POST /v1/integra-contador/consultas com CONSAPURACAO316 (idApuracao, inclusive 0) e LISTAAPURACOES317 "
        "(ano, mês e situação opcionais; MSG_0025 sem apurações); só contribuinte CNPJ, como diz a página do "
        "sistema"
    ),
    ("MIT", "apoio"): (
        "POST /v1/integra-contador/consultas com SITUACAOENC315 (/Apoiar, gratuito): situação do encerramento "
        "pelo protocoloEncerramento (ENCERRAMENTO_EM_CURSO até ENCERRADA)"
    ),
    ("MIT", "transmissão"): (
        "POST /v1/integra-contador/transmissoes com ENCAPURACAO314 (objeto completo da página: período, eventos, "
        "dados iniciais, débitos por grupo, suspensões, TransmissaoImediata; valores com 2 casas), confirmação do "
        "CNPJ e do período (AAAAMM), Idempotency-Key e prova (protocoloEncerramento e idApuracao); só vale como "
        "aceito com a MSG_0024 (200 sem ela fica indeterminado); aceite não é encerramento: o envio à DCTFWeb é "
        "posterior e se acompanha pelo SITUACAOENC315; resposta perdida reconciliada pelo idApuracao novo do "
        "período em LISTAAPURACOES317 (apuração em edição sobrescrita pode manter o número: sem número novo a "
        "operação continua aberta e só a decisão de quem opera a libera). Conferido antes de gastar: movimento e "
        "TransmissaoImediata (MSG_0004, 0005 e 0020), grupo de débito x qualificação e tributação (MSG_0035), "
        "RegimePisCofins, sequências de IdEvento e IdDebito (MSG_0009), débito após evento (MSG_0011), município do "
        "ouro, suspensões e suas referências. Pendente (a página depende da tabela de códigos de débito do MIT, "
        "manual do MIT, que não está nas fontes): periodicidade e sufixo do código (PaDebito, AnoPostergado, "
        "TrimPostergado, AnoDebito), CnpjEstabelecimento, CnpjIncorporacao, CnpjScp, BalancoLucroReal, data do "
        "evento contra o fim do mês e MSG_0030; a Receita valida. Em produção desligada por padrão (D38)"
    ),
    ("AUTENTICAPROCURADOR", "apoio"): (
        "POST /v1/integra-contador/procuradores/termo: o termo XML assinado vai como veio, depois de conferido "
        "como base64 de XML com raiz termoDeAutorizacao (parser endurecido, sem DTD); o token (200 em `dados`, "
        "304 no `etag`/`expires`) fica selado por tenant e procurador até a validade informada e vai no "
        "cabeçalho autenticar_procurador_token das chamadas com `autor`; sem termo válido, nada é enviado"
    ),
}
_SISTEMAS_DE_PARCELAMENTO_INTEGRA = (
    "PARCSN",
    "PARCSN-ESP",
    "PERTSN",
    "RELPSN",
    "PARCMEI",
    "PARCMEI-ESP",
    "PERTMEI",
    "RELPMEI",
)
#: Os oito sistemas de parcelamento têm a mesma entrada e as mesmas mensagens; só a saída de `OBTERPARC` muda de nome.
_IMPLEMENTADOS_INTEGRA.update(
    {
        (sistema, capacidade): texto
        for sistema in _SISTEMAS_DE_PARCELAMENTO_INTEGRA
        for capacidade, texto in (
            (
                "leitura",
                "POST /v1/integra-contador/consultas com PEDIDOSPARC e PARCELASPARAGERAR (dados vazio), OBTERPARC "
                "(numeroParcelamento) e DETPAGTOPARC (numeroParcelamento e anoMesParcela AAAAMM): o `dados` oficial "
                "volta como veio (a consolidação de OBTERPARC muda de nome por sistema; PARCELASPARAGERAR traz "
                "`listaParcela` na tabela e `listaParcelas` no exemplo); `Aviso` de nada encontrado (ER_E001, "
                "ER_N008 a ER_N012) volta como resposta; só contribuinte CNPJ",
            ),
            (
                "geração de guia",
                "POST /v1/integra-contador/emissoes com GERARDAS (parcelaParaEmitir AAAAMM), Idempotency-Key e a trava "
                "por parcela; o Integra-Parcelamento não lista os DAS emitidos (o detalhe de pagamento só traz parcela "
                "paga), então resposta perdida só sai pela decisão de quem opera; o limite de 6 parcelas em aberto "
                "(ER_N015 ou ER_N016) vem da Receita, onde a página o tem (os especiais não)",
            ),
        )
    }
)
#: Evidência por célula implementada (o PGDAS-D tem a dele; os serviços das rotas genéricas, a sua).
_EVIDENCIA_POR_SISTEMA: dict[str, str] = {
    "PGDASD": _EVIDENCIA_INTEGRA_ROTAS,
    **dict.fromkeys(("PGMEI", "CCMEI", "DASNSIMEI"), "tests/test_integra_contador_mei.py"),
    **dict.fromkeys(("PAGTOWEB", "SICALC", "SITFIS"), "tests/test_integra_contador_pagamentos.py"),
    **dict.fromkeys(("CAIXAPOSTAL", "DTE"), "tests/test_integra_contador_caixapostal.py"),
    "DCTFWEB": "tests/test_integra_contador_dctfweb.py",
    "MIT": "tests/test_integra_contador_mit.py",
    **dict.fromkeys(
        _SISTEMAS_DE_PARCELAMENTO_INTEGRA, "tests/test_integra_contador_parcelamentos.py"
    ),
}


def _ids_integra(servico: _ServicoIntegra, capacidade: str) -> tuple[str, ...]:
    return {
        "leitura": servico.leitura,
        "geração de guia": servico.guia,
        "transmissão": servico.transmissao,
        "apoio": servico.apoio,
    }[capacidade]


def _celula_integra_servico(servico: _ServicoIntegra, capacidade: str) -> Celula:
    ids = _ids_integra(servico, capacidade)
    escopo = Escopo(
        identidade=servico.sistema,
        operacao=", ".join(ids),
        requisito=f"Emenda 02 §2 item {servico.secao.split('.')[1]}",
    )
    partes = [
        f"{servico.solucao}, idSistema {servico.sistema}; {_PRECO_POR_CAPACIDADE[capacidade]}",
        f"serviço de procuração no e-CAC: {servico.procuracao}",
    ]
    if servico.publicado:
        partes.append(
            "contrato de entrada e saída publicado em página oficial (campo, tipo e obrigatoriedade; "
            "F-IC-DOC-PAGINAS-20261213)"
        )
        dependencia = Dependencia.CONTRATO_SERPRO
    elif servico.pagina_sem_catalogo:
        partes.append(
            "pesquisa 2026-12-13: a página de especificação existe, mas o Catálogo de Serviços baixado não lista o "
            "serviço e a tabela Serviços x Procuração não o traz: tipo de caminho e procuração não se deduzem dos "
            "serviços irmãos (REQ EMENDA-02 em `nao_encontrado` do manifesto); "
            f"documento que falta: {servico.documento_faltante}"
        )
        dependencia = Dependencia.FONTE_OFICIAL_INDISPONIVEL
    else:
        partes.append(
            "pesquisa 2026-12-13: o catálogo oficial lista o serviço, mas o índice das 315 páginas baixadas e a "
            "busca em apicenter.estaleiro.serpro.gov.br não trazem página de especificação; sem contrato de "
            "entrada e saída não há código a escrever (REQ EMENDA-02 em `nao_encontrado` do manifesto); "
            f"documento que falta: {servico.documento_faltante}"
        )
        dependencia = Dependencia.FONTE_OFICIAL_INDISPONIVEL
    if capacidade == "transmissão":
        partes.append(
            "ato oficial perante a Receita: só com autorização escrita do dono para o CNPJ e o ambiente, depois da "
            "leitura e da guia provadas (Emenda 02 §1 item 4 e §2 item 6)"
        )
    if servico.obs:
        partes.append(servico.obs)
    # Serviço sem página de especificação nunca é implementado, mesmo que o sistema tenha outros que são.
    implementado = (
        _IMPLEMENTADOS_INTEGRA.get((servico.sistema, capacidade)) if servico.publicado else None
    )
    if implementado is not None:
        partes.append(implementado)
        partes.append(_SEM_CHAMADA_REAL)
        return _c(
            DOMINIO_INTEGRA_CONTADOR,
            capacidade,
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            dependencia,
            evidencia=_EVIDENCIA_POR_SISTEMA.get(servico.sistema, _EVIDENCIA_INTEGRA_SERVICOS),
            nota="; ".join(partes),
            fonte=_FONTE_INTEGRA,
            escopo=escopo,
        )
    partes.append(_NOTA_INTEGRA_BASE)
    return _c(
        DOMINIO_INTEGRA_CONTADOR,
        capacidade,
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        dependencia,
        nota="; ".join(partes),
        fonte=_FONTE_INTEGRA,
        escopo=escopo,
    )


_CELULA_CONECTOR_INTEGRA = _c(
    DOMINIO_INTEGRA_CONTADOR,
    "conector comum",
    Implementacao.IMPLEMENTED,
    Validacao.TESTED_INTEGRATION,
    Dependencia.CONTRATO_SERPRO,
    evidencia="tests/test_integra_contador_cliente.py",
    nota=(
        "app/integra_contador/cliente.py conforme docs/adr/0042-conector-integra-contador.md: autenticação "
        "OAuth2 do guia rápido (Basic com consumer key e secret, Role-Type TERCEIROS, client_credentials), "
        "token só em memória com folga e renovação única sob trava no 401, envelope "
        "contratante/autorPedidoDados/contribuinte/pedidoDados com `dados` em string JSON, cabeçalho do token do "
        "procurador, timeout de 30 s, repetição só em /Consultar, /Monitorar e /Apoiar, resultado indeterminado "
        "em /Declarar e /Emitir depois do envio, 400/403/404 e EntradaIncorreta como recusa com código e texto "
        "oficiais; credencial selada no cofre do tenant (PUT /v1/me/integra-contador/credencial, só do dono, "
        "nunca devolvida) e transporte real com o e-CNPJ do contratante conferido antes de conectar; "
        "X-Request-Tag no formato da página (autor, contribuinte e sequencial do catálogo); teto de requisições e "
        "orçamento por tenant (D37, PUT /v1/me/integra-contador/limites, só o dono): em produção, sem limite "
        "nada sai, cada pedido é reservado antes do envio numa transação própria, aviso no cabeçalho a partir do "
        "percentual do dono, custo devolvido quando o Serpro não bilheta (GET /v1/integra-contador/consumo); "
        "preflight de procuração (OBTERPROCURACAO41) e Autentica Procurador (ENVIOXMLASSINADO81) antes de "
        "gastar; operação presa em `enviando` além do prazo (4 vezes a escrita mais longa possível, relógio do "
        "banco) vira indeterminada com trilha e só sai pela consulta e pela decisão de quem opera; "
        + _SEM_CHAMADA_REAL
    ),
    fonte=_FONTE_INTEGRA,
    escopo=Escopo(
        identidade="plataforma Integra Contador", operacao="autenticação, envelope e erros"
    ),
)

_CELULAS_INTEGRA_CONTADOR: tuple[Celula, ...] = (
    _CELULA_CONECTOR_INTEGRA,
    *(
        _celula_integra_servico(servico, capacidade)
        for servico in _SERVICOS_INTEGRA
        for capacidade in _CAPACIDADES_POR_SERVICO
        if _ids_integra(servico, capacidade)
    ),
)


_EVIDENCIA_BACKUP = "tests/test_backup_restore.py"
_EVIDENCIA_OBSERVABILIDADE = "tests/test_observabilidade_operacao.py"

_CELULAS_OPERACAO: tuple[Celula, ...] = tuple(
    _c("Operação e escala (V7 E15)", capacidade, *estado[:3], evidencia=estado[3], nota=estado[4])
    for capacidade, estado in {
        CAPACIDADES_OPERACAO[0]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            _EVIDENCIA_BACKUP,
            "scripts/backup_restore.py com pg_dump/pg_restore reais: documentos, eventos e numeração gerados pelas "
            "rotas, banco destruído, restaurado num banco novo, XML byte a byte, contadores iguais e a próxima "
            "emissão sai com o número seguinte; backup adulterado recusado, restore não sobrescreve; RPO/RTO "
            "medidos e registrados em docs/runbooks/restore-backup.md (10 000 documentos: RTO 5,3 s). Sem PITR/WAL, "
            "sem volume de produção, sem restore em outra versão maior do PostgreSQL",
        ),
        CAPACIDADES_OPERACAO[1]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            _EVIDENCIA_OBSERVABILIDADE,
            "rótulo é o template completo com prefixo (/v1/x e /v2/x distintos; antes saíam como /x), sem valor "
            "de caminho; exceção não tratada entra como 500; histograma cumulativo uma vez só (o bucket passava "
            "do total); /metrics fora da conta",
        ),
        CAPACIDADES_OPERACAO[2]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            _EVIDENCIA_OBSERVABILIDADE,
            "emissão sintética completa (emitir, cancelar, consultar, credencial inválida, corpo inválido, upload "
            "de A1) sob LOG_LEVEL=DEBUG e o formatador de produção: varredura de CPF e CNPJ (dígito verificador "
            "válido), e-mail, chave de API, PEM, senha e .pfx sem achado; controle negativo reprova com signxml "
            "em DEBUG e sqlalchemy.engine em INFO, que vazavam XML e SQL com parâmetros e agora ficam em WARNING",
        ),
        CAPACIDADES_OPERACAO[3]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_trace.py",
            "traceparent do chamador continuado ou descartado se inválido, devolvido na resposta; todo log da "
            "requisição, de qualquer módulo, com trace_id, span_id e request_id; sem vazamento entre requisições "
            "simultâneas; com o rastreamento ligado, os ids são os do span exportado. Não chega ao worker (a fila é "
            "tabela; ADR 0003)",
        ),
        CAPACIDADES_OPERACAO[4]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_rastreamento.py",
            "opcional, desligado sem RASTREAMENTO_OTLP_URL (ADR 0003): spans da requisição, do banco, da chamada ao "
            "autorizador e do job do worker; emissão de NF-e pela rota com PostgreSQL real vira um trace só, que "
            "continua o do chamador; exportação OTLP/HTTP oficial recebida por coletor local no teste; atributos em "
            "lista fechada, com varredura de documento, chave, nome e valor sem achado. Fora: ligação do job com a "
            "requisição que o criou (a fila é tabela), span da entrega de webhook e coletor publicado",
        ),
        CAPACIDADES_OPERACAO[5]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_smoke_imagem.py",
            "scripts/smoke_imagem.py no job 'Imagem Docker' do CI: build de linux/amd64 e linux/arm64 (QEMU) sem "
            "publicar, teto de tamanho, banco PostgreSQL vazio migrado dentro da imagem, alembic check, /health "
            "200 com banco e Redis reais do runner, /version, /metrics e dados de runtime como o usuário sem "
            "privilégio. Verde nas duas arquiteturas no run 49531567581 (main 5e2a6e4, 15/12/2026: build, "
            "tamanho e smoke 'success' nos dois jobs); Dockerfile, smoke e workflow iguais desde então, só a "
            "migration 0047 é posterior e passa pelo CI do próprio PR. Os testes locais provam a decisão do "
            "smoke e o workflow",
        ),
        CAPACIDADES_OPERACAO[6]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_compose_exposicao.py",
            "todo compose do repositório lido: banco e Redis só em 127.0.0.1, sem network_mode host; analisador "
            "provado com controles negativos (sem IP, 0.0.0.0, variável, forma curta, sintaxe longa)",
        ),
        CAPACIDADES_OPERACAO[7]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "tests/test_carga_multi_instancia.py",
            "scripts/carga_multi_instancia.py: processos próprios da API e do worker no mesmo PostgreSQL e Redis, NF-e e "
            "NFS-e na mesma série, autorizador falso com latência e queda. Medição de 17/12/2026 (docs/CARGA.md): 3 APIs, "
            "2 workers, 400 NFS-e e 400 NF-e, 0 número repetido, 0 lacuna sem explicação, conferido em Python e em SQL; "
            "p50/p95/p99 com a máquina dividida, então valem para comparar, não como capacidade. A versão curta roda na "
            "suíte",
        ),
        CAPACIDADES_OPERACAO[8]: (
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.NONE,
            "docs/MUTACAO.md",
            "scripts/mutacao.py, medição de 17/12/2026: 34 alvos críticos por critério escrito, cada um com 80% ou mais "
            "(1090 de 1234 mutantes mortos; módulo com mais de 60 pontos medido por amostra espalhada); demais módulos por "
            "sorteio com semente fixa, 104 de 150 mortos (69,3%; intervalo de 95% de 61,5% a 76,2%), taxa do conjunto e não de "
            "cada módulo. Contra PostgreSQL e Redis reais. scripts.gerar_mutacao --check reprova meta não atingida",
        ),
    }.items()
)

_SIMPLES_COMPLETO = "Simples completo (Emenda 03, A0)"
#: Fronteira adiada de 01/01/2027 para 01/03/2027 (app/tributario/incidencia.py).
_ATE_2026 = "até 02/2027"
_DE_2027 = "de 03/2027 em diante"
_ATE_2032 = "de 03/2027 a 12/2032"
_DE_2033 = "de 01/2033 em diante"
#: Atividade com IPI e ISS simultâneos: extinta em 01/01/2033, e o motor recusa a partir daí.
_SO_ATE_2032 = frozenset({"IPI e ISS simultâneos", "IPI e ISS com ISS acima do teto"})
_EXCEDENTE_SEM_ISS = "ISS acima do teto com o ISS fora do DAS"
_R140 = "sources/oficiais/motor-tributario-2-2026-12-13/resolucao-cgsn-140-2018-vigente.json, "
_LC214 = "sources/oficiais/insumos-2026-12-03/lc-214-2025.htm, art. 517: LC 123/2006, "
_R190 = (
    "sources/oficiais/simples-completo-2026-12-17/resolucao-cgsn-190-2026-vigente.json (art. 1º: Resolução CGSN "
    "140/2018), "
)
_LC227 = "sources/oficiais/simples-completo-2026-12-17/lcp227-2026.htm, "
_SEM_REDISTRIBUICAO = (
    "Pesquisa de 2026-12-17: nem a LC 123/2006 nem a Resolução CGSN 140/2018, com as alterações da 190 e da 196/2026, "
    "dizem como o excedente do ISS do Anexo III se reparte entre os tributos do Anexo II; recusa com essa fonte faltante"
)

#: Regra x vigência: (fonte até 02/2027, fonte de 03/2027 em diante, nota). Fonte `None`: falta regra oficial, com a
#: pesquisa no lugar dela; `NA:` é não aplicável, com o ato. `tests/test_simples_apuracao_rota.py` prova cada célula pela rota.
_REGRAS_DO_SIMPLES: dict[str, tuple[str | None, str | None, str]] = {
    "anexo por atividade e soma da segregação": (
        _R140 + "art. 25, §1º",
        _R190 + "art. 25, §1º, I a II",
        "a soma das parcelas fecha com a receita do mês por mercado, ou recusa; de 03/2027 em diante a indústria vai ao "
        "Anexo I, salvo IPI mantido",
    ),
    "Fator R": (
        _R140 + "art. 26",
        _R190 + "art. 26, §§1º a 5º",
        "folha e receita na mesma janela, corte de 0,28 exato; sem folha, pendente com motivo",
    ),
    "Fator R no início de atividade": (
        _R140 + "art. 26, §6º",
        _R190 + "art. 26, §6º",
        "até 02/2027, folha e receita do próprio mês; de 03/2027 em diante, 0,28 nos dois primeiros meses",
    ),
    "receita acumulada e início de atividade": (
        _R140 + "arts. 21 a 23",
        _R190 + "arts. 21, II, a, e 22, §§2º e 4º",
        "RBT12, RBA e RBAA, interno e externo em separado; média proporcional no início de atividade",
    ),
    "exportação": (
        _R140 + "art. 25, §3º",
        _R190 + "art. 25, §§3º e 4º-B",
        "base própria e tributos imunes fora do DAS",
    ),
    "substituição tributária, antecipação e monofásica": (
        _R140 + "art. 25, §§6º a 8º",
        _R190 + "art. 25, §§6º a 8º",
        "sai só o tributo já recolhido; de 03/2027 em diante alcança IBS e CBS",
    ),
    "ISS retido, de outro município e em valor fixo": (
        _R140 + "art. 25, §9º, e art. 33",
        _R140 + "art. 25, §9º, e art. 33 (sem alteração agendada)",
        "ISS retido sai; o de outro município fica no DAS com o destino; valor fixo com os tetos da norma",
    ),
    "imunidade, isenção e redução": (
        _R140 + "arts. 30 a 35",
        _R140 + "arts. 30 a 35 (sem alteração agendada)",
        "só o tributo alcançado; piso de 2% do ISS fora dos subitens 7.02, 7.05 e 16.01",
    ),
    "cesta básica": (
        _R140 + "art. 36",
        _R190 + "art. 36",
        "isenção e redução do ICMS específicas do Simples",
    ),
    "IPI e ISS simultâneos": (
        _R140 + "art. 25, §1º, VII",
        _LC227 + "art. 181, IV, d (o art. 18, §4º, VI, da LC 123/2006 só acaba em 2033)",
        "Anexo II sem o ICMS, com o ISS do Anexo III",
    ),
    "IPI e ISS com ISS acima do teto": (None, None, _SEM_REDISTRIBUICAO),
    "atividades só com IBS e CBS": (
        "NA:" + _LC227 + "arts. 169 e 182, I, b (efeitos em 01/01/2027, adiados para 01/03/2027)",
        _LC227 + "art. 169; Resolução CGSN 190/2026, art. 25, §1º, I-A e X",
        "bem material sem ICMS no Anexo I e serviço ou bem imaterial sem ISS no Anexo III",
    ),
    "sublimite por UF e ano": (
        _R140 + "arts. 9º a 12 e 24",
        _R190 + "arts. 9º, 12 e 24",
        "valor proporcional no início, trecho acima do sublimite, impedimento com a data do efeito",
    ),
    "RBT12 na 6ª faixa sem sublimite excedido": (
        _R140 + "art. 21, III, b, e art. 22, §5º",
        _R190 + "art. 21, IV, e art. 22, §5º",
        "ICMS, ISS e, de 03/2027 em diante, IBS pela fórmula da 5ª faixa; acima do teto, a última faixa com a receita real",
    ),
    "limite anual e exclusão": (
        _R140 + "arts. 2º, 3º e 24",
        _R190 + "art. 24, II",
        "limite adicional de exportação, excesso até 20% e acima, com a data do efeito; excluída não tem DAS",
    ),
    "ISS acima do teto na partilha": (
        _R140 + "art. 21, III, a; nota (*) dos Anexos III e IV da LC 123/2006",
        _LC214
        + "art. 18, §1º-B, I; nota (*) dos Anexos XX e XXI; Resolução CGSN 196/2026, art. 21, III",
        "excedente repartido pela tabela da lei, conferida número a número com o texto",
    ),
    _EXCEDENTE_SEM_ISS: (
        _R140 + "art. 21, III, a, e art. 25, §1º, VI, VIII e IX, §3º e §9º, II e III",
        _R190
        + "art. 25, §1º, VIII, e §3º; Resolução CGSN 196/2026, art. 21, III (a diferença vai também ao IBS)",
        "ISS retido, em valor fixo, exportado, impedido pelo sublimite ou de atividade sem ISS: o excedente fica nos "
        "demais tributos pela leitura literal, e a resposta traz `avisos`. PENDENTE de confirmação com o PGDAS-D. "
        "Pesquisa de 2026-12-19: nem a Resolução CGSN 140/2018 (com a 190 e a 196/2026), nem o manual do PGDAS-D "
        "v20261113 (exemplos 1 a 12), nem o Perguntas e Respostas mostram esse caso calculado",
    ),
    "regime de caixa": (
        _R140 + "arts. 16, 19 e 144-C",
        "NA:" + _R190 + "art. 16 (receita auferida) e revogação dos arts. 19 e 20",
        "a receita recebida só vale para a base do mês; 12/2026 integra o que falta receber e é o último mês do regime: em 01 e "
        "02/2027 o pedido é recusado, porque o art. 144-C não foi ajustado ao adiamento da incidência",
    ),
}


def _celula_do_simples(regra: str, vigencia: str) -> Celula:
    ate_2026, de_2027, nota = _REGRAS_DO_SIMPLES[regra]
    fonte = ate_2026 if vigencia == _ATE_2026 else de_2027
    estado: tuple[Implementacao, Validacao, Dependencia] = (
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
    )
    if fonte is None:
        estado = (
            Implementacao.IMPLEMENTATION_PENDING,
            Validacao.NONE,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        )
        fonte = ""
    elif fonte.startswith("NA:"):
        estado = (Implementacao.NOT_APPLICABLE, Validacao.NONE, Dependencia.NONE)
        fonte = fonte.removeprefix("NA:")
        nota = f"não existe {vigencia}: o pedido é recusado com o motivo"
    elif regra == _EXCEDENTE_SEM_ISS:
        # Calculado pela leitura do texto, sem exemplo oficial que o prove: não conta como concluída.
        estado = (estado[0], Validacao.TESTED_LOCAL, Dependencia.FONTE_OFICIAL_INDISPONIVEL)
    elif regra == "sublimite por UF e ano" and vigencia == _ATE_2026:
        estado = (*estado[:2], Dependencia.FONTE_OFICIAL_INDISPONIVEL)
        fonte = f"{fonte}; Anexo XII (2018 a 2020); noticia-sublimite-2025.html e noticia-sublimite-2026.html"
        nota += (
            ". Pesquisa de 2026-12-17: 2018 a 2020 no Anexo XII da resolução, 2025 e 2026 nas notícias das Portarias CGSN 49/2024 e "
            "54/2025; 2021 a 2024 (portarias) não estão versionados e são recusados"
        )
    return _c(
        _SIMPLES_COMPLETO,
        f"regra do Simples: {regra}",
        *estado,
        evidencia="tests/test_simples_apuracao_rota.py",
        nota=f"POST /v1/tributario/simples/apuracao: {nota} (ADR 0044)",
        fonte=fonte,
        escopo=Escopo(regime="Simples Nacional", vigencia=vigencia),
    )


_DIVERGENCIA_ANEXO_I = "Anexo I, 6ª faixa, alíquota nominal"
_CELULAS_SIMPLES_COMPLETO = (
    *(
        _celula_do_simples(regra, vigencia)
        for regra in _REGRAS_DO_SIMPLES
        for vigencia in (_ATE_2026, _ATE_2032 if regra in _SO_ATE_2032 else _DE_2027)
    ),
    _c(
        _SIMPLES_COMPLETO,
        "regra do Simples: IPI e ISS simultâneos",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        Dependencia.NONE,
        evidencia="tests/test_simples_apuracao_rota.py",
        nota=(
            "POST /v1/tributario/simples/apuracao: a atividade acaba em 01/01/2033, e o pedido é recusado com "
            "SIMPLES_ATIVIDADE_EXTINTA (ADR 0044)"
        ),
        fonte=_LC227 + "art. 181, IV, d",
        escopo=Escopo(regime="Simples Nacional", vigencia=_DE_2033),
    ),
    # Pendente com dependência externa: a lei e a resolução divergem, e o motor recusa a célula (ADR 0044).
    _c(
        _SIMPLES_COMPLETO,
        f"regra do Simples: {_DIVERGENCIA_ANEXO_I}",
        Implementacao.IMPLEMENTATION_PENDING,
        Validacao.NONE,
        Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        evidencia="tests/test_simples_divergencia_2029.py",
        nota=(
            "divergência LC 214/2025 Anexo XVIII x Res. CGSN 196/2026, Anexo I, 6ª faixa, 2029+; aguarda correção do "
            "CGSN ou da lei. A lei traz 19,00% e a resolução 18,90%; prévia, apuração e conferência do PGDAS-D recusam "
            "com SIMPLES_DIVERGENCIA_DE_FONTES; 2027 e 2028, as outras faixas e os outros anexos são calculados "
            "(ADR 0044)"
        ),
        fonte=(
            "sources/oficiais/insumos-2026-12-03/lc-214-2025.htm, Anexo XVIII; "
            "sources/oficiais/simples-completo-2026-12-17/anexos/resolucao-cgsn-196-I.pdf, p. 1"
        ),
        escopo=Escopo(regime="Simples Nacional", vigencia="de 01/2029 em diante"),
    ),
)


_ADIAMENTO = "Adiamento da CBS, do IBS e do IS (01 e 02/2027)"
_DEPENDE_DO_AJUSTE = (
    "depende do ajuste dos atos normativos e técnicos anunciado no item 5 do comunicado conjunto RFB/CGIBS de 23/12/2026, "
    "que não chegou a esta regra do motor. Pesquisa de 2026-12-27: sources/oficiais/adiamento-rtc-2026-12-24 e "
    "sources/oficiais/leva-dfe-2026-12-23 (os eventos v1.01 são de lote próprio). Lista dos pontos em docs/DECISOES.md"
)
ATO_DA_CBS_DE_2027 = "ato que fixa a alíquota de referência da CBS de 2027"
CBS_DE_2027_CONFERIDA = "alíquota da CBS de 2027 conferida antes do envio"
NFE_PELA_NT_AJUSTADA = "NF-e e NFC-e de 01 e 02/2027 pela nota técnica ajustada"
REDUTOR_DE_2027 = "redutor de compras governamentais de 2027"
_PORTAL_CBS = "sources/oficiais/portal-nfe-2026-12-26/cbs-aliquotas-20261224.xlsx"
_EVIDENCIA_PUBLICADAS = "tests/test_aliquotas_publicadas.py"
#: Regras que seguem o ato publicado, com a data antiga: prontas, mas sem confirmação para 01 e 02/2027.
_REGRAS_SEM_AJUSTE: dict[str, tuple[str, str]] = {
    "vTotNF da NFS-e nacional com IBS e CBS por fora": (
        "o total soma IBS e CBS desde 01/01/2027, como o Anexo I publicado manda; a resposta de 01/01 a 28/02/2027 traz o "
        "aviso TOTAL_COM_CBS_IBS_DE_TESTE (tests/test_nfse_nacional_2027.py)",
        "Anexo I v1.02 da NFS-e nacional, E1555",
    ),
    "cClassTrib com vigência desde 01/01/2027": (
        "as classificações novas valem desde 01/01/2027, como publicadas",
        "tabela de cClassTrib da calculadora 1.7.3",
    ),
    "eventos da reforma com data de habilitação em 2027": (
        "211122 e 211134 liberados em 11/01 (teste) e 18/01/2027 (produção), e a devolução de venda 'anterior a "
        "janeiro/2027', como a NT publicada diz",
        "NT 2026.011 v1.00, cronograma e seção 2.13",
    ),
    "fim do regime de caixa e data das resoluções do Simples": (
        "o DAS de 01 e 02/2027 sai pelas regras de 2026, com aviso na resposta; o regime de caixa continua encerrado em "
        "12/2026",
        "Resolução CGSN 190/2026, art. 9º; Resolução CGSN 196/2026, art. 8º; Resolução CGSN 140/2018, art. 144-C",
    ),
}
VTOTDFE_NA_TRANSICAO = "vTotDFe com IBS e CBS por fora"
TOTAIS_COM_SINAL = "totais com sinal nas notas-fatura"
ITEM_DE_AJUSTE = "item de ajuste de valor negativo (cClass 9000101)"
ALIQUOTAS_NA_TRANSICAO = "alíquotas de 2026 e de 2027 aceitas na transição"
_CELULAS_ADIAMENTO = (
    _c(
        _ADIAMENTO,
        VTOTDFE_NA_TRANSICAO,
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_aviso_total_dfe.py",
        nota=(
            "BP-e, BP-e TA, BP-e TM, evento de excesso de bagagem, CT-e, CT-e OS, CT-e Simplificado, NF3e, NFCom, NFAg e NFGás: até "
            "28/02/2027 o total não soma IBS nem CBS; desde 01/03/2027 (data de Brasília) soma os dois e, nas notas-fatura, tira o "
            "vProd do item de ajuste 9000101 (tests/test_cclass_ajuste.py)"
        ),
        fonte="NT 2027.001 v1.00 de cada modelo, p. 3 e rejeição 365",
        escopo=Escopo(vigencia="01/2027 e 02/2027"),
    ),
    _c(
        _ADIAMENTO,
        TOTAIS_COM_SINAL,
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_notas_fatura_totais.py",
        nota=(
            "NF3e, NFCom, NFAg e NFGás: cClass de dedução e indDevolucao subtraem em cada campo do total. Desde 11/01/2027 em "
            "homologação e 18/01/2027 em produção, soma de -0,01 vai como 0,00 e o vNF da NFGás soma o ICMS ST; de 01/01/2027 até a "
            "véspera, soma negativa de IBS, CBS, Simples, estorno e valor líquido vai como 0,00. Fora: preço final (vItemFinal, "
            "vProdFinal e os campos de desconto e outras despesas), da mesma nota, com data de 01/03/2027"
        ),
        fonte="NT 2027.001 v1.00 de cada modelo: NF3e e NFAg §§4 e 5.4, NFCom §§7 e 8.4, NFGás §§4, 6 e 7.4",
        escopo=Escopo(vigencia="desde 01/2027"),
    ),
    _c(
        _ADIAMENTO,
        ITEM_DE_AJUSTE,
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        evidencia="tests/test_cclass_ajuste.py",
        nota=(
            "NF3e, NFCom, NFAg e NFGás: um por documento, CST 410 e cClassTrib 410999, indSemCST onde o leiaute tem, sem devolução, "
            "valor líquido nem tributo, quantidade 1, vProd que zera a soma negativa dos demais itens e não passa do IBS mais a CBS do "
            "vTotDFe; antes de 01/03/2027 esse limite é zero e o item é recusado"
        ),
        fonte="NT 2027.001 v1.00 de cada modelo, rejeição 1093 (NF3e e NFAg p. 9, NFCom p. 13, NFGás p. 10)",
        escopo=Escopo(vigencia="desde 03/2027"),
    ),
    _c(
        _ADIAMENTO,
        ALIQUOTAS_NA_TRANSICAO,
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia=_EVIDENCIA_PUBLICADAS,
        nota=(
            "BP-e, BP-e TA, BP-e TM, CT-e, CT-e OS, CT-e Simplificado, NFCom, NFAg e NFGás, em produção e homologação: CBS 0,9% ou 10,4%, IBS da UF 0,1% ou "
            "0,05% e do município zero ou 0,05%, em qualquer combinação; desde 01/03/2027, só as de 2027, e a compra governamental "
            "segue a rejeição 347 (NFAg e NFGás). A NF3e não confere a alíquota do ano. A NF-e e a NFC-e aceitam as mesmas (NT 2025.002 v1.62, p. 7)"
        ),
        fonte="NT 2027.001 v1.00 de cada modelo, p. 3 e rejeição 347",
        escopo=Escopo(vigencia="01/2027 e 02/2027"),
    ),
    _c(
        _ADIAMENTO,
        ATO_DA_CBS_DE_2027,
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia=_EVIDENCIA_PUBLICADAS,
        nota=(
            "sem alíquota informada, a CBS de 2027 sai a 10,4%, com aviso da origem no cálculo por item, na simulação e na "
            "apuração; a informada pelo contribuinte prevalece. A Tabela de Alíquotas da CBS (IT 2026.002 v2.00) cita o ato: "
            "Resolução do Senado Federal 61/2026 (10,5%) menos 0,1 ponto percentual do art. 347 da LC 214/2025"
        ),
        fonte=_PORTAL_CBS,
        escopo=Escopo(vigencia="2027"),
    ),
    _c(
        _ADIAMENTO,
        CBS_DE_2027_CONFERIDA,
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia=_EVIDENCIA_PUBLICADAS,
        nota=(
            "NF-e, NFC-e, CT-e, CT-e OS, NFAg, NFGás e NFCom recusam CBS diferente de 10,4% no cClassTrib de alíquota padrão, "
            "com as exceções da NT (tributação regular e gALCZFMCBS, zero; compra da União, 10,5%); homologação de 2026 "
            "aceita também a de 2027; em 01 e 02/2027 passa também a de 2026. CRT 2 sem tpRegimeIBSCBS: CBS zero no CT-e, no CT-e OS e na NFCom, sem conferência na "
            "NF-e e na NFC-e (exceção 4). NFAg e NFGás não têm CRT no leiaute: decide o regime do cadastro com vigência "
            "declarada. O zero é recusado no regime normal, no Simples e no MEI, e aceito com o aviso CBS_ZERO_SEM_REGRA no "
            "excesso de sublimite (analogia com a NFCom) e quando o cadastro não afirma o regime "
            "(tests/test_cbs_zero_cadastro.py). Alíquota uniforme ou fixa e o ano de 2028 ficam com o autorizador: a tabela não traz o número"
        ),
        fonte="NT 2025.002 v1.61, UB56-20 (rejeição 1037); NT 2026.004 v1.02, §3, e NT 2026.005, §6 (rejeição 326)",
        escopo=Escopo(vigencia="2027"),
    ),
    _c(
        _ADIAMENTO,
        REDUTOR_DE_2027,
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia=_EVIDENCIA_PUBLICADAS,
        nota=(
            "39,7%, só em 2027, por app.tributario.aliquotas_publicadas.redutor_compra_governamental e em GET "
            "/v1/tax/aliquotas; NFAg e NFGás recusam gCompraGov com outro redutor (ou diferente de zero, nas exceções do art. "
            "472, parágrafo único, da LC 214/2025) no fornecimento que inicia a operação"
        ),
        fonte="sources/oficiais/portal-nfe-2026-12-26/cbs-redutor-gov-20261224.xlsx",
        escopo=Escopo(vigencia="2027"),
    ),
    _c(
        _ADIAMENTO,
        NFE_PELA_NT_AJUSTADA,
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        Dependencia.NONE,
        evidencia="tests/test_rtc_documentos.py",
        nota=(
            "até 28/02/2027 aceita IBS estadual de 0,1% ou 0,05%, municipal de 0% ou 0,05% e CBS de 0,9% ou 10,4%; a soma na "
            "compra da União e, em produção, a CBS monofásica só ad rem começam em 01/03/2027. O vNFTot continua somando IBS e "
            "CBS, com o aviso TOTAL_COM_CBS_IBS_DE_TESTE. As etapas 2 e 3 (22/03 e 26/04/2027) e a data mínima da perda "
            "(UB118a-30) não mudaram. Também em tests/test_nfe_compra_gov.py e tests/test_nfe_nfce_2027.py. Não confirmado na SEFAZ"
        ),
        fonte=(
            "sources/oficiais/leva-dfe-2026-12-23/nfe-nt-2025.002-v1.62-rtc-nf-e-ibs-cbs-is-261223-1900.pdf, p. 7, 53 a 60, 72 e 75; "
            "sources/oficiais/nfe-2027-2026-12-22/NT-2026.008-v1.02.pdf, VB01-10, p. 7"
        ),
        escopo=Escopo(vigencia="01/2027 e 02/2027"),
    ),
    *(
        _c(
            _ADIAMENTO,
            capacidade,
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_LOCAL,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
            evidencia="tests/test_adiamento_incidencia.py",
            nota=f"{nota}: {_DEPENDE_DO_AJUSTE}",
            fonte=fonte,
            escopo=Escopo(vigencia="01/2027 e 02/2027"),
        )
        for capacidade, (nota, fonte) in _REGRAS_SEM_AJUSTE.items()
    ),
)


#: O contrato v2 (ONB-003) sobre os motores acima: rota própria por modelo, o mesmo envelope.
_NOTA_V2_TRANSPORTE = (
    "POST /v2/{modelo}/documentos sobre o mesmo fluxo da v1, PostgreSQL real e autorizador falso: referência idempotente "
    "com hash do corpo (duas requisições simultâneas, um envio), número e chave do serviço, número da rejeitada "
    "reaproveitado só por substitui_referencia (218/539/609 prendem), estado derivado do que o documento prova, "
    "reconsulta que nunca reenvia, contingência por tipo_emissao, XML e PDF com hash, eventos com a linha gravada antes "
    "da rede e prova do procEvento lida também da consulta, simulação sem rede, produção recusada até a homologação real. "
    "Corpo com as tags do leiaute e _cents/_ppm/_dec (ONB-011/012), lido de volta do XML campo a campo em "
    "tests/test_contrato_v2_tags.py e pela rota em tests/test_contrato_v2_tags_rotas.py; o anterior, com os campos da v1 em "
    "texto decimal, segue aceito como obsoleto. RNTRC, TAF e registro estadual do cofre quando o pedido não "
    "os traz (tests/test_onb_073_transportador.py). Pendente: pgtoVinc (409) e os grupos que respondem "
    "CAPACIDADE_INDISPONIVEL"
)
_CELULAS_CONTRATO_V2 = (
    *(
        _c(
            documento,
            "transmissão",
            Implementacao.IMPLEMENTED,
            Validacao.TESTED_INTEGRATION,
            Dependencia.CREDENCIAMENTO,
            evidencia="tests/test_contrato_v2_transportes.py",
            nota=_NOTA_V2_TRANSPORTE,
            escopo=Escopo(operacao=operacao),
        )
        for documento, operacao in (
            ("CT-e (57)", "contrato v2: CT-e"),
            ("CT-e (57)", "contrato v2: CT-e Simplificado (tpCTe 5/6)"),
            ("CT-e OS (67)", "contrato v2: CT-e OS"),
            ("MDF-e (58)", "contrato v2: MDF-e"),
        )
    ),
    _c(
        "NFS-e nacional",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_contrato_v2_nfse.py",
        nota=(
            "POST /v2/nfse-nacional/documentos sobre a emissão de POST /v1/emissoes, PostgreSQL real e SEFIN falsa: "
            "referência idempotente, prova da ONB-031 (chave de 50 no padrão do leiaute, número, dhProc e tpAmb), "
            "rejeição como estado, reconsulta pela DPS (404 só encerra a tentativa depois da janela do envio), XML, "
            "DANFSe, filiais no mesmo município (ONB-071, tests/test_nfse_filiais.py), cancelamento e "
            "manifestação do prestador com XML por rota e reconsulta do evento incerto. Código do "
            "serviço, tributação do ISS, retenções e IBS/CBS no pedido, com as tags do infDPS, conferidos pelas regras do "
            "Anexo I; substituição com vínculo e XML do 105102; valores da SEFIN em apurado_pela_autoridade, com o total de "
            "2027 (vTotNF) e a simulação que calcula pela competência e passa no XSD "
            "(tests/test_contrato_v2_nfse_conteudo.py e tests/test_nfse_nacional_2027.py). Arredondamento do IBS e da "
            "CBS pela SEFIN sem fonte, a conferir na produção restrita. Obra (serv/obra) por código, CIB ou endereço no Brasil e "
            "no exterior, com E0370 a E0386, impresso, substituição, cancelamento, reconsulta e exportação "
            "(tests/test_nfse_obra.py); DPS do tomador e do intermediário na importação de serviço "
            "(tests/test_nfse_importacao_de_servico.py). Pendentes: DV do CIB (E0373) e CEP no município da prestação (E0380), sem "
            "fonte em sources/: a SEFIN decide"
        ),
        escopo=Escopo(operacao="contrato v2: NFS-e nacional"),
    ),
    _c(
        "NFS-e nacional",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_importacao_emissao.py",
        nota=(
            "POST /v2/nfse-nacional/importacoes, PostgreSQL real e SEFIN falsa: CSV ou TXT com cabeçalho, prévia por linha com as "
            "funções da emissão unitária (nada emitido, numerado nem enviado), confirmação única pelo hash da prévia, emissão "
            "no worker pela referência da linha, sem duplicar em reenvio, dois workers ou queda no meio; linha incerta espera a "
            "reconsulta; cancelamento e prazo de espera só do que não foi enviado; CSV das recusadas para corrigir e reenviar; rodízio "
            "entre empresas. Sem NF-e, NFC-e e outros modelos, "
            "obra, exportação, evento, intermediário e dedução (docs/DECISOES.md, 2026-12-26)"
        ),
        escopo=Escopo(operacao="importação em lote com prévia"),
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CONTRATO_MUNICIPAL,
        evidencia="tests/test_importacao_municipal.py",
        nota=(
            "POST /v2/nfse-municipal/importacoes, PostgreSQL real e município falso: CSV ou TXT com cabeçalho, prévia por linha com as "
            "funções da emissão unitária (nada emitido, numerado nem enviado), confirmação única pelo hash da prévia, emissão "
            "no worker pela referência da linha, sem duplicar em reenvio, dois workers ou queda no meio; linha incerta espera a "
            "reconsulta; cancelamento e prazo de espera só do que não foi enviado; CSV das recusadas para corrigir e reenviar; rodízio "
            "entre empresas. Sem NF-e, NFC-e e outros modelos, "
            "obra, exportação, evento, intermediário e dedução (docs/DECISOES.md, 2026-12-26)"
        ),
        escopo=Escopo(operacao="importação em lote com prévia"),
    ),
)


#: DC-e (modelo 99), E17.6: rota real `/v1/dce` e `/v2/dce/documentos`, PostgreSQL real e transporte falso (ADR 0030).
_EVIDENCIA_DCE = "tests/test_dce_rotas_v1.py"
_EVIDENCIA_DCE_V2 = "tests/test_dce_v2.py"
_EVIDENCIA_DCE_FONTES = "tests/test_dce_fontes.py"
_NOTA_ENDERECO_DCE = (
    "; endereços da página oficial do Portal da DC-e (Ambiente Nacional da DCe, hosts da SEFAZ-PR); "
    "dependência externa: WSDL da DC-e, que não existe em fonte oficial (namespace e elemento de retorno ficam "
    "nao_confirmado no registro SOAP)"
)
_FONTE_SERVICOS_DCE = (
    "Manual DC-e, Visão Geral, §4.1 e §5: o autorizador oferece autorização síncrona de uma DC-e, consulta da "
    "situação, status do serviço e registro de eventos"
)
_FONTE_EVENTOS_DCE = (
    "Manual DC-e, Visão Geral, §3.1: 'A DCe somente possui o evento de Cancelamento'"
)


def _dce(
    capacidade: str,
    implementacao: Implementacao = Implementacao.IMPLEMENTED,
    validacao: Validacao = Validacao.TESTED_INTEGRATION,
    dependencia: Dependencia = Dependencia.NONE,
    *,
    evidencia: str = _EVIDENCIA_DCE,
    nota: str = "",
    fonte: str = "",
) -> Celula:
    return _c(
        "DC-e (99)", capacidade, implementacao, validacao, dependencia, evidencia, nota, fonte
    )


_CELULAS_DCE = (
    _dce(
        "geração",
        nota=(
            "POST /v1/dce e /v2/dce/documentos: marketplace (tpEmit 1), emissão própria (2) e transportadora (3); "
            "chave com o CNPJ de quem assina (NT 2024.001 §3.1), cDC fora da B03-10, infDec com os textos fixos do "
            "Anexo I conferidos contra o PDF, literal da E04-20 em homologação, regras C02 a F03, I06-10/I06-20 e "
            "W16 antes de montar, CNPJ com letras recusado (o TCnpj vigente só tem dígitos), e a de aplicabilidade C02-30 (não contribuinte; MEI só para consumidor e só "
            "depois da vigência da NT v1.40) (tests/test_dce_pedido.py, tests/test_dce_gerador.py). Fisco (0) e "
            "ECT (4) são 409 CAPACIDADE_INDISPONIVEL, e também o papel fora dos declarados pelo operador para o tenant "
            "(`papeis` em /v2/capacidades; Anexo III §§1.2 a 1.4; tests/test_dce_papeis.py). Risco aberto: infSolicDCe vazio exigido pelo XSD e reservado "
            "ao fisco pelo Anexo I (ZB01-10, 229) — só a homologação real responde (ADR 0030, item 4.1)"
        ),
    ),
    _dce(
        "validação XSD",
        nota=(
            "XML da rota validado no dce_v1.00.xsd (PL_DCe_v1.00a NT 2024.001 v1.00, bytes do pacote conferidos "
            "pelo teste) carregado pelo teste; o XSD também roda antes de gravar, e fora do leiaute é 422 "
            "REGRA_LEIAUTE com o caminho do elemento e sem o valor recusado, sem consumir número; dceProc, "
            "eventoDCe, procEventoDCe, consSitDCe e consStatServDCe no XSD"
        ),
    ),
    _dce(
        "assinatura",
        nota=(
            "infDCe assinado (RSA-SHA1, C14N, Visão Geral §4.2.4); DigestValue e SignatureValue recalculados sem "
            "signxml; um byte adulterado invalida; CNPJ-base do certificado = CNPJ de quem assina (F03/F05/F05a); "
            "QR Code em CDATA fora do trecho assinado (ZX02-10)"
        ),
    ),
    _dce(
        "transmissão",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/dce/emitir e /v2/dce/documentos: SOAP 1.2 com a DC-e em XML puro no dceDadosMsg (Visão Geral "
            "§4.2.2 e §5.1.1) e o CDATA preservado no envelope; Idempotency-Key obrigatória no /v1, com a conferência comum do "
            "corpo e do tipo (o modo de emissão fica fora da impressão), e cota de emissão (429/503); documento gravado em "
            "voo antes da rede, sem trava durante ela; timeout fica sem confirmação (504, cstat nulo), SOAP Fault 502, "
            "circuito aberto não envia; produção travada por modelo antes de certificado, número e rede, na emissão, "
            "no evento e na contingência (tests/test_dce_regras_comuns.py); resposta atrasada relê o documento e o "
            "registro do /v2 com trava; transporte falso" + _NOTA_ENDERECO_DCE
        ),
    ),
    _dce(
        "autorização síncrona",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "retDCe conferido no XSD; 100 só autoriza com protDCe desta chave e deste tpAmb, nProt de 16 dígitos (TProt) e dceProc "
            "válido no XSD; rejeição, 100 sem protocolo, nProt de 15, outra chave, outro ambiente, protDCe fora do "
            "leiaute não autorizam; a duplicidade (451, 452 e 453, Anexo I B06-10 a B06-30) fica sem confirmação no /v1, "
            "situacao_incerta no /v2 e manda consultar, sem devolver o número; o veredito de outra DC-e não rejeita esta "
            "(tests/test_dce_prova_retorno.py); /v2 ONB-031 (tests/test_dce_v2.py); retorno sintético"
        ),
    ),
    _dce(
        "autorização assíncrona",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_DCE_FONTES,
        fonte=_FONTE_SERVICOS_DCE + " ('Processo: síncrono', §5.1)",
    ),
    _dce(
        "consulta de recibo",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_DCE_FONTES,
        fonte=_FONTE_SERVICOS_DCE + "; sem lote não há recibo",
    ),
    _dce(
        "consulta por chave/situação",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "POST /v1/dce/{chave}/consultar e /v2 reconsultar: consSitDCe e retConsSitDCe no XSD, chave e ambiente "
            "conferidos, completa a prova de DC-e sem confirmação e grava o procEventoDCe listado; 101 sem o evento com "
            "prova não é cancelamento nem autorização; consulta em produção exige o escopo emissao; GET /v1/dce/status "
            "(DCeStatusServico, 107); 217 depois da emissão encerrada vira erro_envio no /v2 e libera o número"
        ),
    ),
    _dce(
        "cancelamento",
        dependencia=Dependencia.CREDENCIAMENTO,
        nota=(
            "evento 110111, sequência 1, com tpEmit, CNPJAutor = CNPJ da chave e o identificador do usuário "
            "emitente da DC-e (NT 2024.001 §4.1); registro provado pelo nProt de 16 dígitos conferido contra chave, "
            "tipo, sequência e ambiente, todos presentes (retorno sem chDCe, tpEvento ou nSeqEvento fica pendente e a "
            "consulta fecha, tests/test_dce_prova_evento.py; as fontes não dão o cStat do registro: ADR 0030, item 4.5); 573 "
            "sem prova não é aceite (a consulta ou a reconsulta do evento no /v2 a traz, com o pedido e o retorno listados "
            "conferidos campo a campo, tests/test_dce_evento_listado.py); rejeição (501) não cancela; "
            "intenção gravada e reservada antes do envio, sem trava durante a rede; /v2 ONB-040/041/052"
        ),
    ),
    _dce(
        "carta de correção",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_DCE_FONTES,
        fonte=_FONTE_EVENTOS_DCE,
    ),
    _dce(
        "inutilização",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_DCE_FONTES,
        fonte=_FONTE_SERVICOS_DCE + "; não há serviço de inutilização",
    ),
    _dce(
        "manifestação do destinatário",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_DCE_FONTES,
        fonte=_FONTE_EVENTOS_DCE + "; não há evento do destinatário",
    ),
    _dce(
        "distribuição DF-e",
        Implementacao.NOT_APPLICABLE,
        Validacao.NONE,
        evidencia=_EVIDENCIA_DCE_FONTES,
        fonte=(
            _FONTE_SERVICOS_DCE
            + "; a página oficial de serviços não publica distribuição, e o pacote "
            "PL_DCe_100_BT2024.001_SVD não tem seção no manual (ADR 0030, item 1)"
        ),
    ),
    _dce(
        "contingência",
        evidencia="tests/test_dce_contingencia.py",
        nota=(
            "off-line (tpEmis 2, Visão Geral §7; o XSD e a NT v1.10 corrigem o 9 do manual): QR Code com sign "
            "RSA-SHA1 da chave verificado com a chave pública, linha em documentos_contingencia com o prazo do fim "
            "do primeiro dia útil seguinte, transmissão posterior com a mesma chave por "
            "/v1/contingencia/{chave}/transmitir (autoriza; 451, 452 e 453 mandam consultar), DACE 'EMITIDA EM CONTINGÊNCIA'; "
            "também pelo /v2 (tpEmis 2), com estado em_contingencia, avisos de entrada e saída, regularização pela rota e "
            "pelo worker (tests/test_v2_contingencia_servicos.py, tests/test_v2_contingencia_worker.py)"
        ),
    ),
    _dce(
        "representação (PDF)",
        evidencia="tests/test_dace.py",
        nota=(
            "DACE completa e resumida (Anexo II §2.5.1 e §2.5.2): número 999.999.999, chave em 11 blocos e "
            "CODE-128C, modalidade do transporte, protocolo ou 'EMITIDA EM CONTINGÊNCIA', remetente e "
            "destinatário com o CPF mascarado (NT 2024.001 §9), grupo D, itens, textos fixos, QR Code e "
            "'EMITIDA EM HOMOLOGAÇÃO'; GET /v1/dce/{chave}/dace e /v2 pdf (ONB-051)"
            + _NOTA_SITUACAO_IMPRESSA
        ),
    ),
    _dce(
        "armazenamento",
        nota=(
            "XML assinado e dceProc gravados, relidos depois de descartar o pool byte a byte iguais à resposta, "
            "com ETag/X-Sha256; outro tenant recebe 404; CPF, nome e endereço fora de log (mesmo com LOG_LEVEL "
            "DEBUG), de métrica e do 422"
        ),
    ),
    _dce(
        "numeração",
        nota=(
            "reserva atômica por tenant + CNPJ de quem assina + série (0 a 909, NT 2024.001 §8.1) + ambiente "
            "(numeracao_identidade, CHECK com o 99 na migration 0055); cinco requisições simultâneas recebem 1 a 5; erro de leiaute "
            "devolve o número; /v2 reaproveita o número da rejeitada (ONB-022)"
        ),
    ),
)

CELULAS: tuple[Celula, ...] = (
    *_CELULAS_NFSE_NACIONAL,
    *_CELULAS_NFSE_NACIONAL_102,
    *_CELULAS_NFSE_MUNICIPAL,
    *_CELULAS_NFE,
    *_CELULAS_NFCE,
    *_CELULAS_CTE,
    *_CELULAS_CTE_TIPOS_E_MODAIS,
    *_CELULAS_EVENTOS_CTE,
    *_CELULAS_CTE_OS,
    *_CELULAS_CONTRATO_V2,
    *_CELULAS_CONTINGENCIA_CTE,
    *_CELULAS_MDFE,
    *_CELULAS_BPE,
    *_CELULAS_BPE_TM,
    *_CELULAS_BPE_TA,
    *_CELULAS_NFCOM,
    *_CELULAS_NFAG,
    *_CELULAS_NFGAS,
    *_CELULAS_NF3E,
    *_CELULAS_DCE,
    *CELULAS_UNIVERSAIS,
    *_CELULAS_INTEGRA_CONTADOR,
    *_CELULAS_OPERACAO,
    *_CELULAS_SIMPLES_COMPLETO,
    *_CELULAS_ADIAMENTO,
)


def _evidencia_existe(celula: Celula) -> bool:
    """A evidência citada aponta para arquivo que existe no repositório."""
    caminho = celula.evidencia.split("::")[0].split("#")[0].strip()
    return bool(caminho) and (RAIZ / caminho).is_file()


def _validar_integra_contador(vistas: set[tuple[str, str, Escopo]]) -> list[str]:
    """Invariantes do domínio Integra Contador: sem contrato do dono nada passa de TESTED_INTEGRATION (simulador)."""
    erros: list[str] = []
    for esperada in _CELULAS_INTEGRA_CONTADOR:
        if (esperada.documento, esperada.capacidade, esperada.escopo) not in vistas:
            erros.append(
                f"célula Integra Contador ausente: {esperada.capacidade} x {esperada.escopo.identidade}"
            )
    for celula in (c for c in CELULAS if c.documento == DOMINIO_INTEGRA_CONTADOR):
        rotulo = f"{celula.documento} x {celula.capacidade} x {celula.escopo.identidade}"
        if celula.dependencia not in (
            Dependencia.CONTRATO_SERPRO,
            Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        ):
            erros.append(
                f"{rotulo}: dependência deve ser CONTRATO_SERPRO ou FONTE_OFICIAL_INDISPONIVEL"
            )
        estado = (celula.implementacao, celula.validacao)
        if estado == (Implementacao.IMPLEMENTED, Validacao.TESTED_INTEGRATION):
            if celula.dependencia is not Dependencia.CONTRATO_SERPRO:
                erros.append(f"{rotulo}: implementado sem chamada real segue com CONTRATO_SERPRO")
            if not celula.evidencia or not (RAIZ / celula.evidencia).is_file():
                erros.append(f"{rotulo}: TESTED_INTEGRATION sem arquivo de evidência")
        elif estado != (Implementacao.NOT_STARTED, Validacao.NONE):
            erros.append(
                f"{rotulo}: sem contrato e credencial do dono só vale NOT_STARTED/NONE ou "
                "IMPLEMENTED/TESTED_INTEGRATION contra o simulador"
            )
        if not (RAIZ / celula.fonte).is_file():
            erros.append(f"{rotulo}: fonte oficial baixada não existe: {celula.fonte!r}")
    return erros


def validar() -> list[str]:
    """Invariantes da matriz. Devolve a lista de erros (vazia = íntegra)."""
    erros: list[str] = []
    vistas: set[tuple[str, str, Escopo]] = set()
    categorias = (*DOCUMENTOS, *DOMINIOS_UNIVERSAIS)
    capacidades_validas = (
        *CAPACIDADES,
        *CAPACIDADES_UNIVERSAIS,
        *CAPACIDADES_INTEGRA_CONTADOR,
        *CAPACIDADES_EVENTOS,
        *CAPACIDADES_GRUPOS,
        *CAPACIDADES_OPERACAO,
        *(f"regra do Simples: {regra}" for regra in _REGRAS_DO_SIMPLES),
        f"regra do Simples: {_DIVERGENCIA_ANEXO_I}",
        *_REGRAS_SEM_AJUSTE,
        ATO_DA_CBS_DE_2027,
        NFE_PELA_NT_AJUSTADA,
        CBS_DE_2027_CONFERIDA,
        REDUTOR_DE_2027,
        VTOTDFE_NA_TRANSICAO,
        TOTAIS_COM_SINAL,
        ITEM_DE_AJUSTE,
        ALIQUOTAS_NA_TRANSICAO,
    )

    for celula in CELULAS:
        chave = (celula.documento, celula.capacidade, celula.escopo)
        if chave in vistas:
            erros.append(f"célula duplicada: {chave[0]} x {chave[1]} x {chave[2]}")
        vistas.add(chave)

        if not isinstance(celula.implementacao, Implementacao):
            erros.append(
                f"{chave[0]} x {chave[1]}: implementação não é Implementacao: {celula.implementacao!r}"
            )
        if not isinstance(celula.validacao, Validacao):
            erros.append(
                f"{chave[0]} x {chave[1]}: validação não é Validacao: {celula.validacao!r}"
            )
        if not isinstance(celula.dependencia, Dependencia):
            erros.append(
                f"{chave[0]} x {chave[1]}: dependência não é Dependencia: {celula.dependencia!r}"
            )
        if not isinstance(celula.mapeamento_escopo, MapeamentoEscopo):
            erros.append(
                f"{chave[0]} x {chave[1]}: mapeamento de escopo inválido: "
                f"{celula.mapeamento_escopo!r}"
            )
        if celula.mapeamento_escopo is MapeamentoEscopo.COMPLETO and not (
            celula.evidencia or celula.fonte or celula.nota
        ):
            erros.append(
                f"{chave[0]} x {chave[1]}: escopo marcado completo sem evidência de delimitação"
            )
        erros.extend(_validar_mapeamento_escopo(celula))

        if celula.capacidade not in capacidades_validas:
            erros.append(f"capacidade desconhecida: {celula.capacidade!r}")
        if celula.documento not in categorias:
            erros.append(f"documento desconhecido: {celula.documento!r}")

        if celula.validacao in (Validacao.HOMOLOGATED, Validacao.PRODUCTION_VALIDATED):
            if not celula.evidencia:
                erros.append(f"{chave[0]} x {chave[1]}: {celula.validacao} sem evidência")
            elif not (RAIZ / celula.evidencia.split("#")[0]).exists():
                erros.append(f"{chave[0]} x {chave[1]}: evidência inexistente {celula.evidencia!r}")

        if celula.implementacao is Implementacao.NOT_APPLICABLE and not celula.fonte:
            erros.append(f"{chave[0]} x {chave[1]}: NOT_APPLICABLE sem fonte que dispense")

        if celula.dependencia is Dependencia.FONTE_OFICIAL_INDISPONIVEL and not celula.nota:
            erros.append(
                f"{chave[0]} x {chave[1]}: FONTE_OFICIAL_INDISPONIVEL sem registro de pesquisa"
            )

        if celula.evidencia.startswith("tests/"):
            caminho = celula.evidencia.split("::")[0].split("#")[0]
            if not (RAIZ / caminho).exists():
                erros.append(f"{chave[0]} x {chave[1]}: teste citado não existe: {caminho}")

    for documento in DOCUMENTOS:
        for capacidade in CAPACIDADES:
            if (documento, capacidade, Escopo()) not in vistas:
                erros.append(f"célula ausente: {documento} x {capacidade}")

    erros.extend(_validar_integra_contador(vistas))

    celulas_e1 = (*_CELULAS_CTE_OS, *CELULAS_UNIVERSAIS)
    for celula in celulas_e1:
        chave = (celula.documento, celula.capacidade, celula.escopo)
        if chave not in vistas:
            erros.append(f"célula universal E1 ausente: {chave[0]} x {chave[1]} x {chave[2]}")
        inicial = (
            celula.implementacao is Implementacao.NOT_STARTED
            and celula.validacao is Validacao.NONE
            and celula.dependencia is Dependencia.NONE
        )
        # A célula sai do estado inicial quando o trabalho chega: com evidência que existe no
        # repositório, ou como N/A com fonte. Sem isso a regra congelaria o escopo novo para sempre.
        # `FONTE_OFICIAL_INDISPONIVEL` com a pesquisa registrada na nota também sustenta a dependência.
        sustentada = (
            _evidencia_existe(celula)
            or (celula.implementacao is Implementacao.NOT_APPLICABLE and bool(celula.fonte))
            or (
                celula.dependencia is Dependencia.FONTE_OFICIAL_INDISPONIVEL
                and celula.validacao is Validacao.NONE
                and bool(celula.nota)
            )
        )
        if not inicial and not sustentada:
            erros.append(
                f"célula E1 sem evidência deve iniciar NOT_STARTED/NONE/NONE: "
                f"{celula.documento} x {celula.capacidade} x {celula.escopo}"
            )

    return erros


def contagem(por: str) -> dict[str, int]:
    """Conta células por uma das dimensões."""
    campo = {
        "implementacao": "implementacao",
        "validacao": "validacao",
        "dependencia": "dependencia",
    }[por]
    resultado: dict[str, int] = {}
    for celula in CELULAS:
        valor = str(getattr(celula, campo))
        resultado[valor] = resultado.get(valor, 0) + 1
    return dict(sorted(resultado.items()))


def progresso_inventario() -> tuple[int, int, int]:
    """Conta (concluídas, aplicáveis, N/A com fonte) nas células cadastradas."""
    inaplicaveis = sum(
        1
        for celula in CELULAS
        if celula.implementacao is Implementacao.NOT_APPLICABLE and bool(celula.fonte)
    )
    aplicaveis = len(CELULAS) - inaplicaveis
    if aplicaveis <= 0:
        raise ValueError("escopo universal sem células aplicáveis")
    concluidas = sum(
        1
        for celula in CELULAS
        if celula.implementacao is Implementacao.IMPLEMENTED
        and celula.validacao
        in (Validacao.TESTED_INTEGRATION, Validacao.HOMOLOGATED, Validacao.PRODUCTION_VALIDATED)
    )
    return concluidas, aplicaveis, inaplicaveis


def escopos_pendentes() -> int:
    """Conta células ainda sem enumeração completa das dimensões relevantes."""
    return sum(
        c.mapeamento_escopo is not MapeamentoEscopo.COMPLETO or bool(_validar_mapeamento_escopo(c))
        for c in CELULAS
    )


def progresso_escopo() -> tuple[int, int, int]:
    """Percentual da missão V7 (§2): células concluídas sobre células aplicáveis cadastradas.

    O denominador é a grade cadastrada (documento x capacidade, mais os domínios universais), sem as
    `NOT_APPLICABLE` com fonte. Ele mede capacidade funcional provada contra o leiaute, que é o critério
    do "100%" da missão (`IMPLEMENTED` + `TESTED_INTEGRATION` ou melhor). O recorte por UF, município,
    ambiente e identidade não multiplica o denominador: ele é prova de homologação, registrada célula a
    célula quando houver protocolo, e `escopos_pendentes()` diz quantas células ainda não o enumeram.
    Esperar esse recorte para publicar o percentual deixava a matriz sem número nenhum (PR #159).
    """
    return progresso_inventario()


@dataclass
class Resumo:
    total: int = 0
    por_implementacao: dict[str, int] = field(default_factory=dict)
    por_validacao: dict[str, int] = field(default_factory=dict)
    por_dependencia: dict[str, int] = field(default_factory=dict)
