"""Matriz de rastreabilidade (B2): requisito → fonte oficial → implementação → teste → evidência → ambiente.

Por que existe: a matriz de capacidades diz *o que* está pronto; esta diz *por que acreditar*. Um requisito
fiscal sem fonte oficial em `sources/manifest.yaml` é regra inventada — e o gerador reprova. Um requisito
com teste citado que não existe também reprova.

Regras do validador:

- requisito `obrigatorio=True` **precisa** de fonte oficial registrada no manifesto (por `id`);
- toda fonte citada tem de existir no manifesto;
- implementação e teste citados têm de existir no repositório;
- `HOMOLOGATED`/`PRODUCTION_VALIDATED` exigem evidência existente;
- requisito marcado `obrigatorio=False` (decisão interna, sem norma) declara `fonte=""` de propósito.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
MANIFESTO = RAIZ / "sources" / "manifest.yaml"
MANIFESTO_XSD = RAIZ / "data" / "xsd_manifest.json"


@dataclass(frozen=True)
class Requisito:
    id: str
    descricao: str
    fonte: str  # id no manifesto; "" quando a regra é interna
    implementacao: str
    teste: str
    evidencia: str = ""
    ambiente: str = "local"
    obrigatorio: bool = True
    observacao: str = ""


def ids_do_manifesto() -> set[str]:
    """Ids de fonte registrados nos dois estoques de procedência.

    - `sources/manifest.yaml`: documentos e páginas oficiais, com url/órgão/data/sha256.
    - `data/xsd_manifest.json`: schemas versionados em `src/notasbr/schemas`, com hash por arquivo.
      Citados aqui com o prefixo `xsd:` (ex.: `xsd:nfe-4.00/leiauteNFe_v4.00.xsd`).
    """
    ids: set[str] = set()
    if MANIFESTO.exists():
        texto = MANIFESTO.read_text(encoding="utf-8")
        ids |= set(re.findall(r"^\s*-\s*id:\s*([A-Za-z0-9._-]+)\s*$", texto, re.MULTILINE))
    if MANIFESTO_XSD.exists():
        import json

        dados = json.loads(MANIFESTO_XSD.read_text(encoding="utf-8"))
        ids |= {f"xsd:{caminho}" for caminho in dados}
    return ids


REQUISITOS: tuple[Requisito, ...] = (
    Requisito(
        "R-001",
        "DPS da NFS-e nacional no leiaute vigente (NT 009) e validada contra o XSD oficial",
        "F-XSD-NT009-20261124",
        "app/nfse/dps.py",
        "tests/test_nfse_dps.py",
        ambiente="produção restrita",
        observacao="XSD aceito pela SEFIN na autorização real (docs/REFERENCIAS.md §15)",
    ),
    Requisito(
        "R-002",
        "Anexo I (DPS) versionado e conferido por hash antes de gerar",
        "F-ANEXO-I-DPS-20261124",
        "app/nfse/dps.py",
        "tests/test_nfse_contrato.py",
    ),
    Requisito(
        "R-003",
        "Endpoints do ADN/SEFIN por ambiente, com allowlist de host (sem SSRF)",
        "F-MANUAL-ADN-1.1-20261103",
        "app/nfse/transport.py",
        "tests/test_nfse_transport_classificacao.py",
    ),
    Requisito(
        "R-004",
        "Tabela NCM oficial do Siscomex, com procedência e vigência",
        "F-NCM-SISCOMEX",
        "app/tax/ncm.py",
        "tests/test_ncm_tabela.py",
        observacao="15.157 códigos; busca por texto não valida item de nota (8 dígitos)",
    ),
    Requisito(
        "R-005",
        "CEST vigente pelo Convênio ICMS 142/2018; CEST revogado não volta como vigente",
        "F-CEST-CV142",
        "app/tax/cest.py",
        "tests/test_tabelas_fiscais.py",
        observacao="item revogado é excluído da busca",
    ),
    Requisito(
        "R-006",
        "NBS (Nomenclatura Brasileira de Serviços) do Anexo B",
        "F-ANEXO-B-NBS2",
        "app/tax/nbs.py",
        "tests/test_tabelas_fiscais.py",
    ),
    Requisito(
        "R-007",
        "Schemas XSD da NFS-e conferidos por hash no gate",
        "F-XSD-VIA-1.01",
        "scripts/gerar_manifesto_xsd.py",
        "tests/test_schema_dps.py",
    ),
    Requisito(
        "R-008",
        "NF-e modelo 55 no leiaute 4.00, com XML validado contra o XSD versionado",
        "xsd:nfe-4.00/leiauteNFe_v4.00.xsd",
        "app/nfe/gerador.py",
        "tests/test_nfe_pedido.py",
        observacao="XSD em src/notasbr/schemas/nfe-4.00",
    ),
    Requisito(
        "R-009",
        "Assinatura XMLDSig (RSA-SHA256, C14N exclusiva) sobre o infNFe",
        "",
        "app/nfe/assinatura.py",
        "tests/test_assinatura_modulos.py",
        obrigatorio=False,
        observacao="regra técnica (W3C XMLDSig), não norma fiscal brasileira",
    ),
    Requisito(
        "R-010",
        "Idempotência por chave e numeração atômica no banco (sem número repetido)",
        "",
        "app/core/idempotencia.py",
        "tests/test_concorrencia_numeracao.py",
        obrigatorio=False,
        observacao="regra de engenharia; provada com dois contextos de banco",
    ),
    Requisito(
        "R-011",
        "Escopo de chave: leitura em GET/HEAD/OPTIONS, emissao no resto; [] nega",
        "",
        "app/api/deps.py",
        "tests/test_catalogo_erros.py",
        obrigatorio=False,
        observacao="regra de autorização interna",
    ),
    Requisito(
        "R-012",
        "Cobrança de ISS com alíquota em percentual (pAliq), não fração",
        "F-ANEXO-VI-RN-1.04.02",
        "app/nfse/servico.py",
        "tests/test_nfse_servico.py",
        ambiente="produção restrita",
        observacao="unidade errada vale 100x no imposto; rejeição E0429 observada",
    ),
    Requisito(
        "R-013",
        "Código de tributação nacional (cTribNac) do Anexo VII",
        "F-ANEXO-VII-INDOp-1.03.00",
        "app/nfse/dps.py",
        "tests/test_nfse_cstat.py",
    ),
    Requisito(
        "R-014",
        "Indicadores do Anexo VIII (INDOp) respeitados na DPS",
        "F-ANEXO-VIII-1.02.00",
        "app/nfse/dps.py",
        "tests/test_nfse_dps.py",
    ),
    Requisito(
        "R-015",
        "IBS/CBS no XML da NF-e: recusa explícita enquanto faltar PL oficial com hash",
        "F-NT-009-V1.01",
        "app/nfe/reforma.py",
        "tests/test_nfe_reforma.py",
        obrigatorio=False,
        observacao="quando o PL entrar em sources/, a recusa vira emissão e este requisito muda",
    ),
    Requisito(
        "R-016",
        "Prazo de guarda de documento fiscal citado de fonte oficial (CTN art. 173: 5 anos)",
        "F-CTN-L5172",
        "app/core/retencao.py",
        "tests/test_retencao.py",
        obrigatorio=True,
        ambiente="local",
        observacao="o teste lê o arquivo do CTN e confere a letra do art. 173",
    ),
    Requisito(
        "R-017",
        "Não aplicabilidade da inutilização no CT-e modelo 57, leiaute 4.00",
        "F-NT-CTE-2023-001-V1-03",
        "docs/cte-inutilizacao-4.00-bloqueio.md",
        "",
        evidencia="sources/oficiais/insumos-2026-12-06/cte/esquemas/PL_CTe_400_NT2026.001_v1.01_corrigido.zip",
        observacao="NT registra desativação; MOC 4.00 e pacote oficial 4.00 corroboram; escopo não inclui NF-e/NFC-e",
    ),
    Requisito(
        "R-018",
        "infRespTec na NF-e/NFC-e/CT-e/CT-e OS/MDF-e e hashCSRT = base64(SHA-1(CSRT + chave)) na NF-e/NFC-e, "
        "até 5 CSRT por UF",
        "F-INS-nfe-nt-2018-005-v-1-52",
        "app/nfe/responsavel_tecnico.py",
        "tests/test_responsavel_tecnico.py",
        observacao=(
            "o teste confere o sha256 da NT e o exemplo do §2.4; CT-e, CT-e OS e MDF-e sem hashCSRT: o XSD deles "
            "deixa o cálculo para futura NT (tests/test_responsavel_tecnico_transportes.py)"
        ),
    ),
    Requisito(
        "R-019",
        "Preflight por UF: credenciamento da NF-e por tipo e UFs sem confirmação oficial bloqueando",
        "F-INS-raiz-credenciamento-uf-e-municipios",
        "app/api/v2/preflight.py",
        "tests/test_preflight.py",
        obrigatorio=False,
        observacao="levantamento sobre fontes oficiais; RJ, SE, RR, AL, AP, PA e PB pendentes de confirmação",
    ),
)


def validar() -> list[str]:
    erros: list[str] = []
    ids = ids_do_manifesto()
    vistos: set[str] = set()

    for req in REQUISITOS:
        if req.id in vistos:
            erros.append(f"{req.id}: requisito duplicado")
        vistos.add(req.id)

        if req.obrigatorio and not req.fonte:
            erros.append(f"{req.id}: requisito obrigatório sem fonte oficial registrada")
        if req.fonte and req.fonte not in ids:
            erros.append(f"{req.id}: fonte {req.fonte!r} não existe em sources/manifest.yaml")

        for rotulo, caminho in (("implementação", req.implementacao), ("teste", req.teste)):
            if caminho and not (RAIZ / caminho).exists():
                erros.append(f"{req.id}: {rotulo} citada não existe: {caminho}")

        if req.evidencia and not (RAIZ / req.evidencia.split("#")[0]).exists():
            erros.append(f"{req.id}: evidência citada não existe: {req.evidencia}")

    return erros


def por_ambiente() -> dict[str, int]:
    resultado: dict[str, int] = {}
    for req in REQUISITOS:
        resultado[req.ambiente] = resultado.get(req.ambiente, 0) + 1
    return dict(sorted(resultado.items()))
