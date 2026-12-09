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

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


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


class Dependencia(StrEnum):
    NONE = "NONE"
    # 2026-12-04: o proprietario informou que os certificados A1 (PF e PJ) estao na maquina, mas **nao autorizou
    CERTIFICADO_A1 = "CERTIFICADO_A1"
    CREDENCIAMENTO = "CREDENCIAMENTO"
    CSC = "CSC"
    CONTRATO_MUNICIPAL = "CONTRATO_MUNICIPAL"
    FONTE_OFICIAL_INDISPONIVEL = "FONTE_OFICIAL_INDISPONIVEL"
    AUTORIZACAO_DO_DONO = "AUTORIZACAO_DO_DONO"


DOCUMENTOS: tuple[str, ...] = (
    "NFS-e nacional",
    "NFS-e municipal (ABRASF)",
    "NF-e (55)",
    "NFC-e (65)",
    "CT-e (57)",
    "MDF-e (58)",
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


def _c(
    documento: str,
    capacidade: str,
    implementacao: Implementacao,
    validacao: Validacao = Validacao.NONE,
    dependencia: Dependencia = Dependencia.NONE,
    evidencia: str = "",
    nota: str = "",
    fonte: str = "",
) -> Celula:
    return Celula(
        documento, capacidade, implementacao, validacao, dependencia, evidencia, nota, fonte
    )


_CELULAS_NFSE_NACIONAL = (
    _c(
        "NFS-e nacional",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_fase3_emissao.py",
    ),
    _c(
        "NFS-e nacional",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        evidencia="docs/REFERENCIAS.md",
        nota="XSD da DPS aceito pela SEFIN na autorização real (§15)",
    ),
    _c(
        "NFS-e nacional",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        evidencia="docs/REFERENCIAS.md",
        nota="assinatura aceita na autorização real (§15)",
    ),
    _c(
        "NFS-e nacional",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        Dependencia.AUTORIZACAO_DO_DONO,
        "docs/REFERENCIAS.md",
        "Produção Restrita (tpAmb=2) real; produção (tpAmb=1) nunca exercitada, por A6",
    ),
    _c(
        "NFS-e nacional",
        "autorização síncrona",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        evidencia="docs/REFERENCIAS.md",
        nota="cStat 100 em Produção Restrita",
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
    ),
    _c(
        "NFS-e nacional",
        "cancelamento",
        Implementacao.IMPLEMENTED,
        Validacao.HOMOLOGATED,
        evidencia="tests/test_cancelamento.py",
        nota="ciclo real: emitir → consultar → cancelar",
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
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_nfse_roteamento.py",
        nota="ADN implementado; sem chamada real",
    ),
    _c(
        "NFS-e nacional",
        "contingência",
        Implementacao.NOT_STARTED,
        nota="padrão nacional não define contingência; falta decisão/fonte",
    ),
    _c(
        "NFS-e nacional",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia="tests/test_nfe_danfe.py",
        nota="GET /v1/nfe/{chave}/danfe: só documento com protocolo, procNFe validado no XSD antes de virar "
        "papel, PDF real e no-store; nota não autorizada recusa",
    ),
    _c(
        "NFS-e nacional",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_fase3_emissao.py",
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

_CELULAS_NFSE_MUNICIPAL = (
    _c(
        "NFS-e municipal (ABRASF)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_nfse_drivers_abrasf.py",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "validação XSD",
        Implementacao.IMPLEMENTATION_PENDING,
        Validacao.NONE,
        Dependencia.FONTE_OFICIAL_INDISPONIVEL,
        evidencia="docs/auditoria_inicial.md",
        nota="não há pacote oficial versionado por ABRASF/município com proveniência e hash; a versão do cadastro não chega à fábrica e o driver só faz parse XML; não inventar XSD/URL (F9)",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_nfse_drivers_abrasf.py",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "transmissão",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
        nota="sem cliente SOAP municipal",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "autorização síncrona",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "autorização assíncrona",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "consulta de recibo",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "consulta por chave/situação",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "cancelamento",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "carta de correção",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "inutilização",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "manifestação do destinatário",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "distribuição DF-e",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "contingência",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_representacoes_rota.py",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_fase3_emissao.py",
    ),
    _c(
        "NFS-e municipal (ABRASF)",
        "numeração",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CONTRATO_MUNICIPAL,
    ),
)

_CELULAS_NFE = (
    _c(
        "NF-e (55)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_nfe_reforma.py",
        nota=(
            "inclui os grupos IBS/CBS da reforma quando o item traz CST/cClassTrib: o XML assinado passa no "
            "nfe_v4.00.xsd oficial (teste). Sem esses codigos o grupo nao e gerado, e o motor nao os escolhe. "
            "Eventos RTC do emitente (112110-112150) tambem gerados e validados: tests/test_nfe_eventos_rtc.py"
        ),
    ),
    _c(
        "NF-e (55)",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_nfe_pedido.py",
        nota="XSD 4.00 versionado, validado no teste",
    ),
    _c(
        "NF-e (55)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_nfe_pedido.py",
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
        nota="POST /v1/nfe/emitir devolve protocolo e procNFe; HOMOLOGATED só com protocolo real",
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
        nota="GET /v1/nfe/{chave}/situacao e POST .../reconciliar com consSitNFe validado no XSD oficial "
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
            "evento 110111 com campos da MOC 7.0 §4.9.1, envelope validado no XSD oficial; "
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
            "evento 110110 com xCorrecao e xCondUso literal (§4.10.1); sequência por tipo; "
            "HOMOLOGATED depende de credenciamento (D2)"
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
            "HOMOLOGATED depende de credenciamento (D2)"
        ),
    ),
    _c(
        "NF-e (55)",
        "manifestação do destinatário",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia="tests/test_nfe_manifestacao_rota.py",
        nota=(
            "4 eventos (210200/210210/210220/210240) com o mapa do XSD oficial, assinatura por evento, rota e "
            "persistência; falta A1 ICP-Brasil para transmitir. Endpoint do AN confirmado na página oficial"
        ),
    ),
    _c(
        "NF-e (55)",
        "distribuição DF-e",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia="tests/test_nfe_dfe_servico.py",
        nota=(
            "distNSU/consNSU/consChNFe, docZip com teto de descompressão, dedup por NSU e controle de NSU; "
            "namespace/SOAPAction por referências de terceiro corroboradas (D27-A aberto); WSDL oficial 403"
        ),
    ),
    _c(
        "NF-e (55)",
        "contingência",
        Implementacao.IN_PROGRESS,
        Validacao.TESTED_LOCAL,
        Dependencia.AUTORIZACAO_DO_DONO,
        evidencia="tests/test_nfe_epec.py",
        nota=(
            "EPEC (110140) monta, assina e valida no XSD oficial (pacote do portal, D28 resolvido); modos do tpEmis "
            "conferidos contra o leiaute e mapa UF -> SVC-AN/SVC-RS do portal. Falta a TRANSMISSAO ao autorizador "
            "de contingencia e o fluxo de entrada/saida com regularizacao"
        ),
    ),
    _c(
        "NF-e (55)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_representacoes_rota.py",
    ),
    _c(
        "NF-e (55)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_fase3_emissao.py",
    ),
    _c(
        "NF-e (55)",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia="tests/test_nfe_emissao_servico.py",
        nota="reserva atômica chamada por servico.emitir(); a sequência avança 1, 2 e o número é consumido "
        "mesmo quando o envio fica sem confirmação",
    ),
)

_CELULAS_NFCE = (
    _c(
        "NFC-e (65)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        Dependencia.NONE,
        evidencia="tests/test_nfe_pedido.py",
        nota="núcleo local e POST /v1/nfce/gerar montam/assinam mod=65, persistem o XML e geram QR Code v3; sem transmissão",
    ),
    _c(
        "NFC-e (65)",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_nfce_gerador.py",
    ),
    _c(
        "NFC-e (65)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_nfce_gerador.py",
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
        nota="protocolo sintético vinculado à chave modelo65 e persistido no serviço/API com transporte falso; sem homologação",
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
        Validacao.TESTED_LOCAL,
        Dependencia.CERTIFICADO_A1,
        evidencia="tests/test_nfce_consulta_recibo.py",
        nota=(
            "fila idempotente por tenant/chave, estados locais e simulação de 103/104/100/106; "
            "consReciNFe real e homologação continuam fora do escopo"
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
        Implementacao.IN_PROGRESS,
        Validacao.TESTED_LOCAL,
        Dependencia.CERTIFICADO_A1,
        evidencia="tests/test_nfce_cancelamento.py",
        nota=(
            "intenção idempotente, retorno sintético e preparação local do XML assinado 110111, validado "
            "no XSD oficial; fingerprint do certificado registrado. Sem transporte, transmissão ou "
            "autorização fiscal; CSC pertence ao QR Code (MOC 7.0 §4.9)"
        ),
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
        Validacao.TESTED_LOCAL,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_nfe_inutilizacao_rota.py",
        nota=(
            "POST /v1/nfe/inutilizacao seleciona o endpoint de modelo 65 e envia mod=65 com transporte "
            "e resposta sintéticos; sem transmissão oficial. HOMOLOGATED depende de credenciamento (D2)"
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
        Dependencia.CSC,
    ),
    _c(
        "NFC-e (65)",
        "contingência",
        Implementacao.IN_PROGRESS,
        Validacao.TESTED_LOCAL,
        Dependencia.NONE,
        evidencia="tests/test_nfce_regularizacao.py",
        nota=(
            "QR v3 offline local e fila idempotente de regularização por tenant têm contrato e testes; "
            "reenvio/transmissão e regularização por UF continuam fora do lote"
        ),
    ),
    _c(
        "NFC-e (65)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_representacoes_rota.py",
        nota="cupom/DANFE NFC-e gerado a partir do XML",
    ),
    _c(
        "NFC-e (65)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_nfe_pedido.py",
        nota="XML assinado persistido em FiscalDocument sem protocolo, pois a rota é local-only",
    ),
    _c(
        "NFC-e (65)",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        Dependencia.NONE,
        evidencia="tests/test_nfe_pedido.py",
        nota="reserva por tenant + série + modelo, com chamadas sequenciais sem chave repetida",
    ),
)

_CELULAS_CTE = (
    _c(
        "CT-e (57)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_transporte_rotas.py",
    ),
    _c(
        "CT-e (57)",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_transporte_rotas.py",
    ),
    _c(
        "CT-e (57)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_transporte_rotas.py",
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
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
    ),
    _c(
        "CT-e (57)",
        "consulta de recibo",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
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
        nota="evento 110111 com retEventoCTe 135/573; falta credenciamento para homologar (D2)",
    ),
    _c(
        "CT-e (57)",
        "carta de correção",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_cte_evento_rotas.py",
        nota="evento 110110 com xCondUso copiado do XSD; falta credenciamento para homologar (D2)",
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
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
    ),
    _c(
        "CT-e (57)",
        "contingência",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
    ),
    _c(
        "CT-e (57)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_representacoes_rota.py",
    ),
    _c(
        "CT-e (57)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_transporte_emissao_rota.py",
        nota="XML assinado da rota local persistido sem protocolo, pois não há transmissão",
    ),
    _c(
        "CT-e (57)",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia="tests/test_transporte_emissao_rota.py",
        nota="reserva atômica por tenant+série+modelo; chave é composta quando identidade é omitida",
    ),
)

_CELULAS_MDFE = (
    _c(
        "MDF-e (58)",
        "geração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_transporte_rotas.py",
    ),
    _c(
        "MDF-e (58)",
        "validação XSD",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_transporte_rotas.py",
    ),
    _c(
        "MDF-e (58)",
        "assinatura",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_transporte_rotas.py",
    ),
    _c(
        "MDF-e (58)",
        "transmissão",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_mdfe_transmissao.py",
        nota="POST /v1/transportes/mdfe/emitir: transporte falso; falta credenciamento para homologar (D2)",
    ),
    _c(
        "MDF-e (58)",
        "autorização síncrona",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_mdfe_transmissao.py",
        nota="retMDFe 100/103/105 e persistência de mdfeProc; sem protocolo não autoriza",
    ),
    _c(
        "MDF-e (58)",
        "autorização assíncrona",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
    ),
    _c(
        "MDF-e (58)",
        "consulta de recibo",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
    ),
    _c(
        "MDF-e (58)",
        "consulta por chave/situação",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.CREDENCIAMENTO,
        evidencia="tests/test_transportes_consulta_rota.py",
        nota="rota /v1/transportes/consulta usa resposta sintética, parser retConsSitMDFe e reconciliação tenant/modelo/chave; sem SEFAZ real",
    ),
    _c(
        "MDF-e (58)",
        "cancelamento",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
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
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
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
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
    ),
    _c(
        "MDF-e (58)",
        "contingência",
        Implementacao.NOT_STARTED,
        Validacao.NONE,
        Dependencia.CREDENCIAMENTO,
    ),
    _c(
        "MDF-e (58)",
        "representação (PDF)",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_representacoes_rota.py",
    ),
    _c(
        "MDF-e (58)",
        "armazenamento",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_LOCAL,
        evidencia="tests/test_transporte_emissao_rota.py",
        nota="XML assinado da rota local persistido sem protocolo, pois não há transmissão",
    ),
    _c(
        "MDF-e (58)",
        "numeração",
        Implementacao.IMPLEMENTED,
        Validacao.TESTED_INTEGRATION,
        Dependencia.NONE,
        evidencia="tests/test_transporte_emissao_rota.py",
        nota="reserva atômica por tenant+série+modelo; chave é composta quando identidade é omitida",
    ),
)

CELULAS: tuple[Celula, ...] = (
    *_CELULAS_NFSE_NACIONAL,
    *_CELULAS_NFSE_MUNICIPAL,
    *_CELULAS_NFE,
    *_CELULAS_NFCE,
    *_CELULAS_CTE,
    *_CELULAS_MDFE,
)

#: Tabela "antes → depois": como cada célula era classificada na matriz antiga (uma dimensão) e por quê.
ANTES_DEPOIS: tuple[tuple[str, str, str], ...] = (
    (
        "NFC-e: geração, XSD, assinatura",
        "BLOCKED (CSC)",
        "IMPLEMENTED · TESTED_LOCAL — geração, assinatura e QR v3 local; transmissão permanece fora do lote",
    ),
    (
        "NF-e: transmissão",
        "BLOCKED (credenciamento)",
        "IMPLEMENTATION_PENDING · CREDENCIAMENTO — módulos existem, rota não",
    ),
    ("NF-e: eventos", "BLOCKED", "NOT_STARTED · CREDENCIAMENTO — nenhum evento implementado"),
    ("NF-e: contingência", "BLOCKED", "NOT_STARTED · CREDENCIAMENTO — depende de transmissão"),
    (
        "CT-e/MDF-e: transmissão",
        "BLOCKED",
        "IMPLEMENTATION_PENDING · CREDENCIAMENTO — esqueleto de 32/27 linhas",
    ),
    (
        "CT-e/MDF-e: eventos",
        "PARTIAL/BLOCKED",
        "NOT_STARTED · CREDENCIAMENTO — nenhum evento implementado",
    ),
    (
        "NFS-e nacional: transmissão",
        "PARTIAL",
        "HOMOLOGATED em produção restrita · AUTORIZACAO_DO_DONO para produção",
    ),
    (
        "IBS/CBS na NF-e",
        "PARTIAL",
        "IMPLEMENTATION_PENDING · NONE — pacote 010h traz gIBSCBS/gIBS/gCBS em DFeTiposBasicos; "
        "implementação em F6",
    ),
)


def validar() -> list[str]:
    """Invariantes da matriz. Devolve a lista de erros (vazia = íntegra)."""
    erros: list[str] = []
    vistas: set[tuple[str, str]] = set()

    for celula in CELULAS:
        chave = (celula.documento, celula.capacidade)
        if chave in vistas:
            erros.append(f"célula duplicada: {chave[0]} x {chave[1]}")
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

        if celula.capacidade not in CAPACIDADES:
            erros.append(f"capacidade desconhecida: {celula.capacidade!r}")
        if celula.documento not in DOCUMENTOS:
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
            if (documento, capacidade) not in vistas:
                erros.append(f"célula ausente: {documento} x {capacidade}")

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


@dataclass
class Resumo:
    total: int = 0
    por_implementacao: dict[str, int] = field(default_factory=dict)
    por_validacao: dict[str, int] = field(default_factory=dict)
    por_dependencia: dict[str, int] = field(default_factory=dict)
