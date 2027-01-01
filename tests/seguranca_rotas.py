"""Cenário de ataque entre tenants, compartilhado pelos testes de segurança (E9).

O tenant A tem recursos reais de cada tipo que uma rota `/v1` identifica (emissão, certificado,
apuração, lote, laudo, credencial municipal, NF-e, NFC-e e as filas dela, CT-e). O tenant B tem chave de
escopo completo, certificado ativo e endpoints SEFAZ configurados — para que uma recusa venha do vínculo
do recurso, e não de pré-condição faltando. Nenhuma chamada sai para a rede: toda dependência
`obter_transporte*` das rotas vira dublê.

`CASOS` é o registro rota -> como atacar; o inventário em `test_seguranca_bola.py` garante que toda
rota com identificador está nele (ou classificada como pública/plataforma).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from typing import Any

import pytest
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import (
    AmbienteFiscal,
    StatusCancelamentoNfce,
    StatusConsultaReciboNfce,
    StatusFatura,
    StatusRegularizacao,
    StatusWebhook,
    TipoDocumento,
)
from app.db.models.exportacao import Exportacao, ExportacaoParte
from app.db.models.importacao import Importacao
from app.db.models.integra_contador import OperacaoIntegraContador
from app.db.models.invoice import (
    DfeDocumento,
    FiscalDocument,
    Invoice,
    NfeEvento,
    NfeEventoRTC,
    NfeManifestacao,
)
from app.db.models.logo_emitente import LogoEmitente
from app.db.models.municipio import MunicipioNFSe, ProvedorNFSe
from app.db.models.nfce_cancelamento import NfceCancelamento
from app.db.models.nfce_consulta_recibo import NfceConsultaRecibo
from app.db.models.nfce_regularizacao import NfceRegularizacao
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal, StatusLoteMunicipal
from app.db.models.ops import WebhookDelivery
from app.db.models.produtor_rural import ProdutorRural
from app.db.models.responsavel_tecnico import CsrtTenant
from app.db.models.vendas import Venda
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import select

from notasbr.chave import montar_chave
from tests import dce_comum
from tests.contrato_v2_comum import situacao
from tests.contrato_v2_nfse_comum import corpo as corpo_da_nfse
from tests.cteos_comum import ret_cons_sit
from tests.nfe_comum import ecoar, retorno_evento, retorno_nfe, tenant_com_escopo
from tests.test_apuracao import COMPETENCIA, preparar
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_lotes import csv_de

CNPJ = "11222333000181"


def _chave(modelo: str, numero: int) -> str:
    return montar_chave(
        c_uf="52",
        aamm="2612",
        cnpj=CNPJ,
        modelo=modelo,
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf=f"{numero:08d}",
    )


@dataclass(frozen=True, slots=True)
class Caso:
    """Ataque de B contra o recurso `recurso` de A.

    `espera_404`: a rota resolve o recurso no banco do tenant; recurso alheio e inexistente dão 404.
    Quando falso, a rota não busca recurso local pelo identificador (consulta ao autorizador,
    manifestação do destinatário, recibo do lote): o que se exige é a equivalência e o banco de A
    intocado.
    """

    recurso: str
    espera_404: bool = True
    json: dict[str, Any] | None = None
    params: dict[str, str] = field(default_factory=dict)
    #: Nome do parâmetro de query que leva o identificador (rotas sem parâmetro de caminho).
    na_query: str | None = None
    #: Parâmetros de caminho com valor fixo (o `{modelo}` do `/v2`, o `{tipo}`/`{sequencia}` do evento): só
    #: o que sobra recebe o identificador atacado.
    fixos: dict[str, str] = field(default_factory=dict)
    #: Cabeçalhos próprios do caso (o `Idempotency-Key` que a rota exige antes de olhar o recurso).
    cabecalhos: dict[str, str] = field(default_factory=dict)
    #: O que o autorizador simulado responde: recebe o identificador e o corpo enviado.
    autorizador: Callable[[str, bytes], bytes] | None = None
    #: A resposta é igual para o dono e para quem não é: o que o prova é esta tabela de A, que só a chamada dele muda.
    efeito: str | None = None


_PNG_1X1 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC"
)
_JUSTIFICATIVA = "Cliente desistiu da compra antes da entrega"
_SIMULADO = {"cstat": "135", "motivo": "retorno sintetico"}
_NFE_V2 = {"modelo": "nfe"}
_EVENTO_V2 = {
    "tipo": "cancelamento",
    "idempotencia": "bola-evento-0001",
    "dados": {"justificativa": _JUSTIFICATIVA},
}

_EVENTO_NFSE = {**_EVENTO_V2, "dados": {"c_motivo": "1", "x_motivo": _JUSTIFICATIVA}}
_SUBSTITUTA_NFSE = {
    **{campo: valor for campo, valor in corpo_da_nfse().items() if campo != "ambiente"},
    "cMotivo": "99",
    "xMotivo": _JUSTIFICATIVA,
}


def _encerrada(chave: str, _enviado: bytes) -> bytes:
    """A consulta diz a nota encerrada, sem o evento: só o documento do dono ganha a marca."""
    return situacao(chave, cstat="101")


def _cte_encerrado(_chave: str, _enviado: bytes) -> bytes:
    return ret_cons_sit("101", com_protocolo=False, motivo="Cancelamento homologado")


def _evento_registrado(chave: str, enviado: bytes) -> bytes:
    return ecoar(retorno_evento(chave=chave), enviado)


def _substituta() -> dict[str, Any]:
    """Corpo válido da substituição municipal: a recusa tem de vir do recurso alheio, e não do formato."""
    pedido = corpo_da_nfse()
    del pedido["ambiente"]
    return {**pedido, "referencia": "b" * 32, "codigo_cancelamento": "1"}


#: Modelos do v2 com rotas literais que nasceram juntas (`app/api/v2/transportes.py` e `nfse.py`).
MODELOS_V2_LITERAIS = (
    "cte",
    "cteos",
    "cte-simplificado",
    "mdfe",
    "nfse-nacional",
    "nfse-municipal",
)

CASOS: dict[str, Caso] = {
    # NFS-e (emissões)
    "GET /v1/emissoes/{invoice_id}": Caso("invoice"),
    "POST /v1/emissoes/{invoice_id}/reconciliar": Caso("invoice"),
    "GET /v1/emissoes/{invoice_id}/danfse": Caso("invoice"),
    "GET /v1/emissoes/{invoice_id}/representacao": Caso("invoice"),
    "POST /v1/emissoes/{invoice_id}/cancelamento": Caso(
        "invoice", json={"c_motivo": "1", "x_motivo": "Cliente desistiu do servico contratado"}
    ),
    "POST /v1/emissoes/{invoice_id}/eventos": Caso(
        "invoice", json={"codigo": "202201", "campos": {}}
    ),
    "POST /v1/emissoes/{invoice_id}/substituicao": Caso(
        "invoice",
        json={"valor": "10.00", "descricao": "Servico refeito", "codigo_cancelamento": "1"},
        cabecalhos={"Idempotency-Key": "bola-substituicao-0001"},
    ),
    # Lote de RPS da NFS-e municipal
    "GET /v1/nfse/lotes-rps/{lote_id}": Caso("lote_rps"),
    "POST /v1/nfse/lotes-rps/{lote_id}/consultar": Caso("lote_rps"),
    # Certificados
    "POST /v1/me/certificados/{certificado_id}/ativar": Caso("certificado"),
    "DELETE /v1/me/certificados/{certificado_id}": Caso("certificado"),
    "GET /v1/me/certificados/{certificado_id}/usos": Caso("certificado"),
    # Credencial municipal: o identificador é o município, a credencial é do tenant.
    "DELETE /v1/credenciais-municipais/{codigo_ibge}": Caso("credencial"),
    # Alíquota de IBS/CBS informada: o identificador é o ano, a alíquota é do tenant (como a credencial
    # municipal). GET e DELETE de B com o ano de A dão o mesmo 404 do ano inexistente.
    "GET /v1/me/aliquotas-ibscbs/{ano}": Caso("aliquota_ano"),
    "DELETE /v1/me/aliquotas-ibscbs/{ano}": Caso("aliquota_ano"),
    # O PUT grava no espaço de quem chama: 2027 de B não é 2027 de A.
    "PUT /v1/me/aliquotas-ibscbs/{ano}": Caso(
        "aliquota_ano",
        espera_404=False,
        json={"aliquota_cbs": "0.09", "aliquota_ibs": "0.001", "fonte_ato": "LC 214/2025"},
        efeito="tenant_aliquotas_ibscbs",
    ),
    # Apuração, lote, laudo
    "GET /v1/apuracoes/{apuracao_id}": Caso("apuracao"),
    "POST /v1/apuracoes/{apuracao_id}/guia": Caso("apuracao"),
    "GET /v1/lotes/{lote_id}": Caso("lote"),
    "GET /v1/tax/audit/{registro_id}": Caso("laudo"),
    "GET /v1/tax/audit/{registro_id}/integridade": Caso("laudo"),
    "GET /v1/tax/audit": Caso("trace", espera_404=False, na_query="trace_id"),
    # NF-e
    "GET /v1/nfe/{chave}/situacao": Caso(
        "nfe",
        espera_404=False,
        params={"uf": "GO"},
        autorizador=_encerrada,
        efeito="fiscal_documents",
    ),
    "POST /v1/nfe/{chave}/reconciliar": Caso("nfe", params={"uf": "GO"}),
    "GET /v1/nfe/{chave}/danfe": Caso("nfe"),
    "POST /v1/nfe/{chave}/manifestar": Caso("nfe", espera_404=False, json={"tipo": "210210"}),
    "GET /v1/nfe/{chave}/manifestacoes": Caso("nfe", espera_404=False),
    "POST /v1/nfe/{chave}/eventos-rtc": Caso(
        "nfe",
        espera_404=False,
        json={"tipo": "112110", "ind_quitacao": "1"},
        autorizador=_evento_registrado,
    ),
    "GET /v1/nfe/{chave}/eventos-rtc": Caso("nfe", espera_404=False),
    "POST /v1/nfe/{chave}/cancelar": Caso("nfe", json={"justificativa": _JUSTIFICATIVA}),
    "POST /v1/nfe/{chave}/carta-correcao": Caso(
        "nfe", json={"correcao": "Corrigir o endereco de entrega para Rua B, 200"}
    ),
    # Lista filtrada: a chave de A e a inexistente dão a B a mesma lista vazia.
    "GET /v1/nfe/dfe/recebidos": Caso("recebido", espera_404=False, na_query="chave"),
    "POST /v1/nfe/recibos/{recibo}": Caso("recibo", espera_404=False, params={"uf": "GO"}),
    # NFC-e
    "POST /v1/nfce/{chave}/regularizacao": Caso("nfce", params={"uf": "GO"}),
    "GET /v1/nfce/{chave}/regularizacao": Caso("nfce"),
    "POST /v1/nfce/{chave}/regularizacao/simular": Caso("nfce", json=_SIMULADO),
    "POST /v1/nfce/{chave}/cancelamento": Caso("nfce", json={"justificativa": _JUSTIFICATIVA}),
    "GET /v1/nfce/{chave}/cancelamento": Caso("nfce"),
    "POST /v1/nfce/{chave}/cancelamento-substituicao": Caso(
        "nfce",
        json={
            "justificativa": _JUSTIFICATIVA,
            "chave_substituta": "52261211222333000181650010000000991000000009",
        },
    ),
    "POST /v1/nfce/{chave}/cancelamento/preparar": Caso("nfce"),
    "POST /v1/nfce/{chave}/cancelamento/simular": Caso("nfce", json=_SIMULADO),
    "POST /v1/nfce/{chave}/recibo": Caso("nfce", json={"recibo": "521234567890123"}),
    "GET /v1/nfce/{chave}/recibo": Caso("nfce"),
    "POST /v1/nfce/{chave}/recibo/simular": Caso("nfce", json=_SIMULADO),
    "GET /v1/nfce/{chave}/situacao": Caso(
        "nfce",
        espera_404=False,
        params={"uf": "GO"},
        autorizador=_encerrada,
        efeito="fiscal_documents",
    ),
    # Contingência: a linha de A (NFC-e off-line) é buscada por tenant + chave.
    "GET /v1/contingencia/{chave}": Caso("nfce"),
    "POST /v1/contingencia/{chave}/transmitir": Caso("nfce"),
    "POST /v1/contingencia/{chave}/epec": Caso("nfce"),
    "GET /v1/contingencia/{chave}/representacao": Caso("nfce"),
    "POST /v1/nfce/{chave}/reconciliar": Caso("nfce", params={"uf": "GO"}),
    # CT-e
    "POST /v1/transportes/cte/{chave}/cancelar": Caso(
        "cte", json={"justificativa": _JUSTIFICATIVA}
    ),
    "POST /v1/transportes/cte/{chave}/carta-correcao": Caso(
        "cte",
        json={"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "PRESTACAO DE SERVICO"}]},
    ),
    "POST /v1/transportes/cte/{chave}/registro-multimodal": Caso(
        "cte", json={"registro": "TRANSBORDO NO PORTO DE SANTOS"}
    ),
    "POST /v1/transportes/cte/{chave}/comprovante-entrega": Caso(
        "cte",
        json={
            "data_hora": "2026-12-01T10:00:00-03:00",
            "documento_recebedor": "12345678",
            "nome_recebedor": "RECEBEDOR TESTE",
            "imagem_base64": "aW1hZ2Vt",
            "data_hora_hash": "2026-12-01T10:05:00-03:00",
        },
    ),
    "POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar": Caso(
        "cte", json={"protocolo_comprovante": "135260000000002"}
    ),
    "POST /v1/transportes/cte/{chave}/insucesso-entrega": Caso(
        "cte", json={"data_hora_tentativa": "2026-12-01T10:00:00-03:00", "motivo": "1"}
    ),
    "POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar": Caso(
        "cte", json={"protocolo_insucesso": "135260000000002"}
    ),
    "GET /v1/transportes/consulta": Caso(
        "cte",
        na_query="chave",
        params={"documento": "cte", "uf": "GO", "ambiente": "2"},
        autorizador=_cte_encerrado,
    ),
    # CT-e OS
    "POST /v1/transportes/cte-os/{chave}/cancelar": Caso(
        "cteos", json={"justificativa": _JUSTIFICATIVA}
    ),
    "POST /v1/transportes/cte-os/{chave}/carta-correcao": Caso(
        "cteos",
        json={"correcoes": [{"grupo": "compl", "campo": "xObs", "valor": "OBSERVACAO"}]},
    ),
    "POST /v1/transportes/cte-os/{chave}/gtv": Caso(
        "cteos",
        # Evento revogado (NT CT-e 2023.001): 422 EVENTO_REVOGADO para o documento alheio e para o inexistente.
        espera_404=False,
        json={
            "guias": [
                {
                    "numero": "1001",
                    "identificador": "AIDF1",
                    "data_emissao": "2026-12-01",
                    "digito": "7",
                    "quantidade": "3",
                    "especies": [{"tipo": "1"}],
                    "remetente": {"nome": "BANCO REMETENTE", "uf": "GO", "cnpj": "11222333000181"},
                    "destinatario": {"nome": "LOJA DESTINO", "uf": "DF", "cpf": "11144477735"},
                }
            ]
        },
    ),
    "GET /v1/transportes/cte-os/{chave}": Caso("cteos"),
    "GET /v1/transportes/cte-os/{chave}/xml": Caso("cteos"),
    # NF3e
    "GET /v1/nf3e/{chave}": Caso("nf3e"),
    "GET /v1/nf3e/{chave}/xml": Caso("nf3e"),
    "GET /v1/nf3e/{chave}/pdf": Caso("nf3e"),
    "POST /v1/nf3e/{chave}/consultar": Caso("nf3e"),
    "POST /v1/nf3e/{chave}/cancelar": Caso("nf3e", json={"justificativa": _JUSTIFICATIVA}),
    # MDF-e
    "POST /v1/transportes/mdfe/{chave}/cancelar": Caso(
        "mdfe", json={"justificativa": _JUSTIFICATIVA}
    ),
    "POST /v1/transportes/mdfe/{chave}/encerrar": Caso("mdfe", json={"municipio_ibge": "5208707"}),
    "POST /v1/transportes/mdfe/{chave}/condutores": Caso(
        "mdfe", json={"nome": "CONDUTOR DE TESTE", "cpf": "11144477735"}
    ),
    "POST /v1/transportes/mdfe/{chave}/pagamento-operacao": Caso(
        "mdfe",
        json={
            "quantidade_viagens": 1,
            "numero_viagem": 1,
            "pagamentos": [
                {
                    "cnpj": "11222333000181",
                    "componentes": [{"tipo": "04", "valor": "10.00"}],
                    "valor_contrato": "10.00",
                    "forma_pagamento": "0",
                    "pix": "chave-pix-do-frete",
                }
            ],
        },
    ),
    "POST /v1/transportes/mdfe/{chave}/alteracao-pagamento": Caso(
        "mdfe",
        json={
            "pagamento": {
                "cnpj": "11222333000181",
                "componentes": [{"tipo": "04", "valor": "10.00"}],
                "valor_contrato": "10.00",
                "forma_pagamento": "0",
                "pix": "chave-pix-do-frete",
            }
        },
    ),
    # Confirmação do serviço: o MDF-e é o que o tenant recebeu (contratante); o de outro tenant é inexistente.
    "POST /v1/transportes/mdfe/{chave}/confirmacao-servico": Caso("recebido_mdfe", json={}),
    "POST /v1/transportes/mdfe/{chave}/dfe": Caso(
        "mdfe",
        json={
            "municipio_carregamento_ibge": "5208707",
            "municipio_carregamento": "GOIANIA",
            "documentos": [
                {
                    "municipio_descarga_ibge": "5201108",
                    "municipio_descarga": "ANAPOLIS",
                    "chave_nfe": _chave("55", 95),
                }
            ],
        },
    ),
}


#: Contrato v2: a `referencia` é o identificador do recurso; `{modelo}` é catálogo.
CASOS.update(
    {
        "GET /v2/{modelo}/documentos/{referencia}": Caso("referencia_v2", fixos=_NFE_V2),
        "POST /v2/{modelo}/documentos/{referencia}/reconsultar": Caso(
            "referencia_v2", fixos=_NFE_V2
        ),
        "POST /v2/{modelo}/documentos/{referencia}/regularizar": Caso(
            "referencia_v2", fixos=_NFE_V2
        ),
        "GET /v2/{modelo}/documentos/{referencia}/xml": Caso("referencia_v2", fixos=_NFE_V2),
        "GET /v2/{modelo}/documentos/{referencia}/pdf": Caso("referencia_v2", fixos=_NFE_V2),
        "POST /v2/{modelo}/documentos/{referencia}/eventos": Caso(
            "referencia_v2", fixos=_NFE_V2, json=_EVENTO_V2
        ),
        "GET /v2/{modelo}/documentos/{referencia}/eventos": Caso("referencia_v2", fixos=_NFE_V2),
        # A série é do tenant: B vê a própria numeração (vazia) para a série de A e para uma inexistente.
        "GET /v2/{modelo}/series/{serie}": Caso("serie_nfe", espera_404=False, fixos=_NFE_V2),
        "POST /v2/webhooks/entregas/{entrega_id}/reprocessar": Caso("entrega_v2"),
        "POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar": Caso(
            "referencia_v2", fixos={**_NFE_V2, "idempotencia": "evento-de-a-0001"}
        ),
        "GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": Caso(
            "referencia_v2", fixos={**_NFE_V2, "tipo": "cancelamento", "sequencia": "1"}
        ),
        # NF3e: motor próprio com rotas literais (`/v2/nf3e/...`), a referência é o recurso.
        "GET /v2/nf3e/documentos/{referencia}": Caso("referencia_nf3e"),
        "POST /v2/nf3e/documentos/{referencia}/reconsultar": Caso("referencia_nf3e"),
        "GET /v2/nf3e/documentos/{referencia}/xml": Caso("referencia_nf3e"),
        "GET /v2/nf3e/documentos/{referencia}/pdf": Caso("referencia_nf3e"),
        "POST /v2/nf3e/documentos/{referencia}/eventos": Caso("referencia_nf3e", json=_EVENTO_V2),
        "GET /v2/nf3e/documentos/{referencia}/eventos": Caso("referencia_nf3e"),
        "POST /v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar": Caso(
            "referencia_nf3e", fixos={"idempotencia": "evento-de-a-0001"}
        ),
        "GET /v2/nf3e/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": Caso(
            "referencia_nf3e", fixos={"tipo": "cancelamento", "sequencia": "1"}
        ),
        # CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional: motor próprio com rotas literais, como a NF3e.
        **{
            f"{rota.replace('{modelo}', modelo)}": Caso(
                f"referencia_{modelo}",
                fixos=fixos,
                json=None
                if corpo is None
                else (_EVENTO_NFSE if modelo.startswith("nfse") else corpo),
            )
            for modelo in MODELOS_V2_LITERAIS
            for rota, fixos, corpo in (
                ("GET /v2/{modelo}/documentos/{referencia}", {}, None),
                ("POST /v2/{modelo}/documentos/{referencia}/reconsultar", {}, None),
                ("GET /v2/{modelo}/documentos/{referencia}/xml", {}, None),
                ("GET /v2/{modelo}/documentos/{referencia}/pdf", {}, None),
                ("POST /v2/{modelo}/documentos/{referencia}/eventos", {}, _EVENTO_V2),
                ("GET /v2/{modelo}/documentos/{referencia}/eventos", {}, None),
                (
                    "POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
                    {"idempotencia": "evento-de-a-0001"},
                    None,
                ),
                (
                    "GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
                    {"tipo": "cancelamento", "sequencia": "1"},
                    None,
                ),
            )
        },
        "POST /v2/nfse-nacional/documentos/{referencia}/substituicao": Caso(
            "referencia_nfse-nacional",
            json=_SUBSTITUTA_NFSE,
            cabecalhos={"Idempotency-Key": _SUBSTITUTA_NFSE["referencia"]},
        ),
        "POST /v2/nfse-municipal/documentos/{referencia}/substituicao": Caso(
            "referencia_nfse-municipal",
            json=_substituta(),
            cabecalhos={"Idempotency-Key": "b" * 32},
        ),
        "GET /v2/nfse-municipal/lotes/{referencia}": Caso("lote_nfse_v2"),
        "POST /v2/nfse-municipal/lotes/{referencia}/reconsultar": Caso("lote_nfse_v2"),
        # Importação em lote: a de outro tenant é igual a inexistente, inclusive para confirmar e baixar o CSV.
        "GET /v2/{modelo}/importacoes/{importacao_id}": Caso(
            "importacao", fixos={"modelo": "nfse-nacional"}
        ),
        "GET /v2/{modelo}/importacoes/{importacao_id}/linhas": Caso(
            "importacao", fixos={"modelo": "nfse-nacional"}
        ),
        "GET /v2/{modelo}/importacoes/{importacao_id}/recusadas": Caso(
            "importacao", fixos={"modelo": "nfse-nacional"}
        ),
        "POST /v2/{modelo}/importacoes/{importacao_id}/cancelar": Caso(
            "importacao", fixos={"modelo": "nfse-nacional"}
        ),
        "POST /v2/{modelo}/importacoes/{importacao_id}/confirmar": Caso(
            "importacao", fixos={"modelo": "nfse-nacional"}, json={"hash_previa": "0" * 64}
        ),
        # A série é a da configuração fiscal do tenant: B não vê a de A.
        "GET /v2/nfse-nacional/series/{serie}": Caso("serie_nfse", espera_404=False),
        "GET /v2/nfse-municipal/series/{serie}": Caso("serie_nfse", espera_404=False),
        # Recebidos: a chave identifica a nota recebida pelo tenant; a de outro tenant é igual a inexistente.
        "GET /v2/recebidos/{chave}": Caso("recebido"),
        "GET /v2/recebidos/{chave}/xml": Caso("recebido"),
        "GET /v2/recebidos/{chave}/pdf": Caso("recebido"),
        "POST /v2/recebidos/{chave}/manifestacao": Caso("recebido", json={"tipo": "ciencia"}),
        "POST /v2/recebidos/{chave}/eventos": Caso(
            "recebido_cte",
            json={
                "tipo": "desacordo",
                "idempotencia": "desacordo-1",
                "dados": {"observacao": "MERCADORIA NAO FOI ENTREGUE"},
            },
        ),
        "GET /v2/recebidos/{chave}/eventos": Caso("recebido_cte"),
        "POST /v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar": Caso(
            "recebido_cte", fixos={"idempotencia": "desacordo-1"}
        ),
        "GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml": Caso(
            "recebido", fixos={"tipo": "ciencia", "sequencia": "1"}
        ),
        # BP-e (modelo 63): a chave no v1 e a referência no v2 identificam o documento do tenant.
        "GET /v1/bpe/{chave}": Caso("bpe"),
        "GET /v1/bpe/{chave}/xml": Caso("bpe"),
        "GET /v1/bpe/{chave}/dabpe": Caso("bpe"),
        "POST /v1/bpe/{chave}/consultar": Caso("bpe"),
        "POST /v1/bpe/{chave}/eventos": Caso(
            "bpe", json={"tipo": "cancelamento", "dados": {"justificativa": _JUSTIFICATIVA}}
        ),
        "GET /v1/bpe/{chave}/eventos": Caso("bpe"),
        "GET /v2/bpe/documentos/{referencia}": Caso("referencia_bpe"),
        "POST /v2/bpe/documentos/{referencia}/reconsultar": Caso("referencia_bpe"),
        "GET /v2/bpe/documentos/{referencia}/xml": Caso("referencia_bpe"),
        "GET /v2/bpe/documentos/{referencia}/pdf": Caso("referencia_bpe"),
        "POST /v2/bpe/documentos/{referencia}/eventos": Caso("referencia_bpe", json=_EVENTO_V2),
        "GET /v2/bpe/documentos/{referencia}/eventos": Caso("referencia_bpe"),
        "GET /v2/bpe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": Caso(
            "referencia_bpe", fixos={"tipo": "cancelamento", "sequencia": "1"}
        ),
        "GET /v1/bpe-tm/{chave}": Caso("bpe_tm"),
        "GET /v1/bpe-tm/{chave}/xml": Caso("bpe_tm"),
        "POST /v1/bpe-tm/{chave}/consultar": Caso("bpe_tm"),
        "POST /v1/bpe-tm/{chave}/eventos": Caso(
            "bpe_tm", json={"tipo": "cancelamento", "dados": {"justificativa": _JUSTIFICATIVA}}
        ),
        "GET /v1/bpe-tm/{chave}/eventos": Caso("bpe_tm"),
        "GET /v2/bpe-tm/documentos/{referencia}": Caso("referencia_bpe_tm"),
        "POST /v2/bpe-tm/documentos/{referencia}/reconsultar": Caso("referencia_bpe_tm"),
        "GET /v2/bpe-tm/documentos/{referencia}/xml": Caso("referencia_bpe_tm"),
        "POST /v2/bpe-tm/documentos/{referencia}/eventos": Caso(
            "referencia_bpe_tm", json=_EVENTO_V2
        ),
        "GET /v2/bpe-tm/documentos/{referencia}/eventos": Caso("referencia_bpe_tm"),
        "GET /v2/bpe-tm/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": Caso(
            "referencia_bpe_tm", fixos={"tipo": "cancelamento", "sequencia": "1"}
        ),
        "GET /v1/bpe-ta/{chave}": Caso("bpe_ta"),
        "GET /v1/bpe-ta/{chave}/protocolo": Caso("bpe_ta"),
        "GET /v1/bpe-ta/{chave}/xml-assinado": Caso("bpe_ta"),
        "GET /v1/bpe-ta/{chave}/dabpe": Caso("bpe_ta"),
        "POST /v1/bpe-ta/{chave}/consultar": Caso("bpe_ta"),
        "POST /v1/bpe-ta/{chave}/eventos": Caso(
            "bpe_ta", json={"tipo": "cancelamento", "dados": {"justificativa": _JUSTIFICATIVA}}
        ),
        "GET /v1/bpe-ta/{chave}/eventos": Caso("bpe_ta"),
        "GET /v2/bpe-ta/documentos/{referencia}": Caso("referencia_bpe_ta"),
        "POST /v2/bpe-ta/documentos/{referencia}/reconsultar": Caso("referencia_bpe_ta"),
        "GET /v2/bpe-ta/documentos/{referencia}/protocolo": Caso("referencia_bpe_ta"),
        "GET /v2/bpe-ta/documentos/{referencia}/xml-assinado": Caso("referencia_bpe_ta"),
        "GET /v2/bpe-ta/documentos/{referencia}/pdf": Caso("referencia_bpe_ta"),
        "POST /v2/bpe-ta/documentos/{referencia}/eventos": Caso(
            "referencia_bpe_ta", json=_EVENTO_V2
        ),
        "GET /v2/bpe-ta/documentos/{referencia}/eventos": Caso("referencia_bpe_ta"),
        "GET /v2/bpe-ta/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": Caso(
            "referencia_bpe_ta", fixos={"tipo": "cancelamento", "sequencia": "1"}
        ),
        # NFCom (modelo 62): a chave no v1 e a referência no v2 identificam o documento do tenant.
        "GET /v1/nfcom/{chave}": Caso("nfcom"),
        "GET /v1/nfcom/{chave}/xml": Caso("nfcom"),
        "GET /v1/nfcom/{chave}/danfecom": Caso("nfcom"),
        "POST /v1/nfcom/{chave}/consultar": Caso("nfcom"),
        "POST /v1/nfcom/{chave}/cancelar": Caso("nfcom", json={"justificativa": _JUSTIFICATIVA}),
        "POST /v1/nfcom/{chave}/vincular-pagamento": Caso(
            "nfcom",
            json={
                "pgto": {
                    "nPag": 1,
                    "idTransacao": "PIX-0001",
                    "tpMeioPgto": "17",
                    "CNPJReceb": "11222333000181",
                    "CNPJBasePSP": "00000000",
                }
            },
        ),
        "POST /v1/nfcom/{chave}/cancelar-vinculacao": Caso(
            "nfcom", json={"protocolo_vinculacao": "3432600000000456"}
        ),
        "GET /v1/nfag/{chave}": Caso("nfag"),
        "GET /v1/nfag/{chave}/xml": Caso("nfag"),
        "GET /v1/nfag/{chave}/danfag": Caso("nfag"),
        "POST /v1/nfag/{chave}/consultar": Caso("nfag"),
        "POST /v1/nfag/{chave}/cancelar": Caso("nfag", json={"justificativa": _JUSTIFICATIVA}),
        "POST /v1/nfag/{chave}/vincular-pagamento": Caso(
            "nfag",
            json={
                "pgto": {
                    "nPag": 1,
                    "idTransacao": "PIX-0001",
                    "tpMeioPgto": "17",
                    "CNPJReceb": "11222333000181",
                    "CNPJBasePSP": "00000000",
                }
            },
        ),
        "POST /v1/nfag/{chave}/cancelar-vinculacao": Caso(
            "nfag", json={"protocolo_vinculacao": "3432600000000456"}
        ),
        "GET /v2/nfag/documentos/{referencia}": Caso("referencia_nfag"),
        "POST /v2/nfag/documentos/{referencia}/reconsultar": Caso("referencia_nfag"),
        "GET /v2/nfag/documentos/{referencia}/xml": Caso("referencia_nfag"),
        "GET /v2/nfag/documentos/{referencia}/pdf": Caso("referencia_nfag"),
        "POST /v2/nfag/documentos/{referencia}/eventos": Caso("referencia_nfag", json=_EVENTO_V2),
        "GET /v2/nfag/documentos/{referencia}/eventos": Caso("referencia_nfag"),
        "GET /v2/nfag/documentos/{referencia}/eventos-fisco": Caso("referencia_nfag"),
        "GET /v2/nfag/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": Caso(
            "referencia_nfag", fixos={"tipo": "cancelamento", "sequencia": "1"}
        ),
        "GET /v1/nfgas/{chave}": Caso("nfgas"),
        "GET /v1/nfgas/{chave}/xml": Caso("nfgas"),
        "GET /v1/nfgas/{chave}/danfgas": Caso("nfgas"),
        "POST /v1/nfgas/{chave}/consultar": Caso("nfgas"),
        "POST /v1/nfgas/{chave}/cancelar": Caso("nfgas", json={"justificativa": _JUSTIFICATIVA}),
        "POST /v1/nfgas/{chave}/vincular-pagamento": Caso(
            "nfgas",
            json={
                "pgto": {
                    "nPag": 1,
                    "idTransacao": "PIX-0001",
                    "tpMeioPgto": "17",
                    "CNPJReceb": "11222333000181",
                    "CNPJBasePSP": "00000000",
                }
            },
        ),
        "POST /v1/nfgas/{chave}/cancelar-vinculacao": Caso(
            "nfgas", json={"protocolo_vinculacao": "3432600000000456"}
        ),
        "GET /v2/nfgas/documentos/{referencia}": Caso("referencia_nfgas"),
        "POST /v2/nfgas/documentos/{referencia}/reconsultar": Caso("referencia_nfgas"),
        "GET /v2/nfgas/documentos/{referencia}/xml": Caso("referencia_nfgas"),
        "GET /v2/nfgas/documentos/{referencia}/pdf": Caso("referencia_nfgas"),
        "POST /v2/nfgas/documentos/{referencia}/eventos": Caso("referencia_nfgas", json=_EVENTO_V2),
        "GET /v2/nfgas/documentos/{referencia}/eventos": Caso("referencia_nfgas"),
        "GET /v2/nfgas/documentos/{referencia}/eventos-fisco": Caso("referencia_nfgas"),
        "GET /v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": Caso(
            "referencia_nfgas", fixos={"tipo": "cancelamento", "sequencia": "1"}
        ),
        "GET /v2/nfcom/documentos/{referencia}": Caso("referencia_nfcom"),
        "POST /v2/nfcom/documentos/{referencia}/reconsultar": Caso("referencia_nfcom"),
        "GET /v2/nfcom/documentos/{referencia}/xml": Caso("referencia_nfcom"),
        "GET /v2/nfcom/documentos/{referencia}/pdf": Caso("referencia_nfcom"),
        "POST /v2/nfcom/documentos/{referencia}/eventos": Caso("referencia_nfcom", json=_EVENTO_V2),
        "GET /v2/nfcom/documentos/{referencia}/eventos": Caso("referencia_nfcom"),
        "GET /v2/nfcom/documentos/{referencia}/eventos-fisco": Caso("referencia_nfcom"),
        "GET /v2/nfcom/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": Caso(
            "referencia_nfcom", fixos={"tipo": "cancelamento", "sequencia": "1"}
        ),
        # DC-e (modelo 99): a chave no v1 e a referência no v2 identificam o documento do tenant.
        "GET /v1/dce/{chave}": Caso("dce"),
        "GET /v1/dce/{chave}/xml": Caso("dce"),
        "GET /v1/dce/{chave}/dace": Caso("dce"),
        "POST /v1/dce/{chave}/consultar": Caso("dce"),
        "POST /v1/dce/{chave}/cancelar": Caso("dce", json={"justificativa": _JUSTIFICATIVA}),
        "GET /v2/dce/documentos/{referencia}": Caso("referencia_dce"),
        "POST /v2/dce/documentos/{referencia}/reconsultar": Caso("referencia_dce"),
        "GET /v2/dce/documentos/{referencia}/xml": Caso("referencia_dce"),
        "GET /v2/dce/documentos/{referencia}/pdf": Caso("referencia_dce"),
        "POST /v2/dce/documentos/{referencia}/eventos": Caso("referencia_dce", json=_EVENTO_V2),
        "GET /v2/dce/documentos/{referencia}/eventos": Caso("referencia_dce"),
        "POST /v2/dce/documentos/{referencia}/eventos/{idempotencia}/reconsultar": Caso(
            "referencia_dce", fixos={"idempotencia": "evento-de-a-0001"}
        ),
        "GET /v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml": Caso(
            "referencia_dce", fixos={"tipo": "cancelamento", "sequencia": "1"}
        ),
        # Desacordo do tomador: o documento é o CT-e (ou CT-e OS) que o tenant recebeu; o de outro tenant é igual
        # a inexistente.
        "POST /v1/transportes/cte/{chave}/desacordo": Caso(
            "recebido_cte", json={"observacao": "MERCADORIA NAO FOI ENTREGUE"}
        ),
        "POST /v1/transportes/cte/{chave}/desacordo/cancelar": Caso(
            "recebido_cte", json={"protocolo_desacordo": "135260000000002"}
        ),
        "POST /v1/transportes/cte-os/{chave}/desacordo": Caso(
            "recebido_cteos", json={"observacao": "SERVICO NAO FOI PRESTADO"}
        ),
        "POST /v1/transportes/cte-os/{chave}/desacordo/cancelar": Caso(
            "recebido_cteos", json={"protocolo_desacordo": "135260000000002"}
        ),
        # Venda → documento (ADR 0016): a referência é da venda do tenant; a de A é igual a inexistente para B.
        "GET /v2/vendas/{referencia}": Caso("venda"),
        "POST /v2/vendas/{referencia}/pagamento-confirmado": Caso("venda"),
        # Apagar CSRT é idempotente (204 com ou sem o registro): B apaga no próprio espaço, e a foto prova
        # que o CSRT PR/01 de A continua lá.
        # Exportação em lote (ADR 0025): o id é do pedido de A; de B (ou inexistente) é o mesmo 404.
        "GET /v1/exportacoes/{exportacao_id}": Caso("exportacao"),
        "DELETE /v1/exportacoes/{exportacao_id}": Caso("exportacao"),
        "GET /v1/exportacoes/{exportacao_id}/arquivo": Caso("exportacao"),
        "DELETE /v1/me/responsavel-tecnico/csrt/{uf}/{id_csrt}": Caso(
            "csrt", espera_404=False, fixos={"uf": "PR"}, efeito="csrt_tenant"
        ),
        # Integra Contador (ADR 0042): a operação (declaração ou guia) é do tenant; a de A é igual a inexistente.
        "GET /v1/integra-contador/operacoes/{operacao_id}": Caso("operacao_integra"),
        "POST /v1/integra-contador/operacoes/{operacao_id}/reconciliar": Caso("operacao_integra"),
        # Número de declaração e de DAS são da Receita, não do banco: B só consulta com a credencial dele (aqui
        # sem credencial, recusa igual para o número de A e para o inexistente).
        "GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}": Caso(
            "declaracao_pgdasd",
            espera_404=False,
            params={"ambiente": "simulacao", "contribuinte": CNPJ},
        ),
        "GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato": Caso(
            "das_pgdasd",
            espera_404=False,
            params={"ambiente": "simulacao", "contribuinte": CNPJ},
        ),
        # Série do produtor rural (`/v1/me`): a série é endereço dentro do tenant de quem chama, não identificador
        # global. B grava e apaga a 920 no próprio espaço (fixa nas duas chamadas); a foto prova que a série 920 de A
        # continua amarrada ao CPF de A.
        "PUT /v1/me/produtores-rurais/{serie}": Caso(
            "produtor",
            espera_404=False,
            json={"cpf": "11144477735", "uf": "GO", "ie": "987654321"},
            fixos={"serie": "920"},
            efeito="produtores_rurais",
        ),
        "DELETE /v1/me/produtores-rurais/{serie}": Caso(
            "produtor", espera_404=False, fixos={"serie": "920"}, efeito="produtores_rurais"
        ),
        # Logotipo do emitente (`/v1/me`): o documento é endereço dentro do tenant de quem chama. O mesmo CNPJ de A,
        # no espaço de B, é cadastro próprio de B; a foto prova que a logo de A não muda.
        "PUT /v1/me/logos/{documento}": Caso(
            "logo", espera_404=False, json={"imagem_base64": _PNG_1X1}, efeito="logos_emitente"
        ),
        "GET /v1/me/logos/{documento}": Caso("logo", espera_404=False),
        "DELETE /v1/me/logos/{documento}": Caso("logo", espera_404=False, efeito="logos_emitente"),
    }
)


class _Duble:
    """Transporte SOAP sem rede: a mesma resposta para A e para B, salvo a que o caso declara."""

    responder: Callable[[bytes], bytes] | None = None

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if self.responder is not None:
            return self.responder(corpo)
        return retorno_nfe("<cStat>999</cStat><xMotivo>sonda</xMotivo>")


def _sobrescrever_transportes(app) -> _Duble:
    """Toda dependência `obter_transporte*` das rotas v1 e v2 vira dublê: nenhum teste sai para a rede."""
    import importlib
    import pkgutil

    import app.api.v1 as v1
    import app.api.v2 as v2

    duble = _Duble()
    for pacote in (v1, v2):
        for info in pkgutil.iter_modules(pacote.__path__):
            modulo = importlib.import_module(f"{pacote.__name__}.{info.name}")
            for nome in dir(modulo):
                if nome.startswith("obter_transporte"):
                    app.dependency_overrides[getattr(modulo, nome)] = lambda: duble
    return duble


def _documento(
    tenant_id: uuid.UUID,
    tipo: TipoDocumento,
    chave: str,
    *,
    xml: str = "<NFe/>",
    autorizado: str = "<nfeProc/>",
) -> FiscalDocument:
    return FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=tipo,
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        chave=chave,
        numero="1",
        serie="1",
        recibo="521234567890123",
        codigo_status="100",
        protocolo="135260000000001",
        xml_assinado=xml,
        xml_autorizado=autorizado,
    )


def _com_prova(assinado: bytes, raiz_proc: str | None) -> str:
    """O autorizado do BP-e: `bpeProc`/`bpeTMProc` (assinado + `protBPe`); no TA não há processado, a prova é o `protBPe`."""
    from lxml import etree

    from tests import bpe_comum as c

    raiz = etree.fromstring(assinado)
    chave = raiz.find(f"{{{c.NS}}}infBPe").get("Id")[3:]
    prot = c.prot_bpe(chave).replace("<protBPe", f'<protBPe xmlns="{c.NS}"', 1)
    if raiz_proc is None:
        return prot
    proc = etree.Element(f"{{{c.NS}}}{raiz_proc}", nsmap={None: c.NS}, versao="1.00")
    proc.append(raiz)
    proc.append(etree.fromstring(prot.encode()))
    return etree.tostring(proc).decode("utf-8")


@cache
def _processados_bpe() -> dict[str, tuple[str, str, str]]:
    """BP-e, TM e TA montados pelos geradores (os dos testes do DABPE), com a prova de autorização: o controle positivo do
    download é o XML e o PDF de verdade, e não o mesmo erro para o dono e para quem tem vínculo. Chave, assinado, autorizado."""
    from app.certificates.cofre import CertificadoA1

    from tests import test_bpe_dabpe, test_bpe_variantes_dabpe

    cert = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    xmls = {
        "bpe": (test_bpe_dabpe._xml(cert), "bpeProc"),
        "bpe_tm": (test_bpe_variantes_dabpe._tm(cert), "bpeTMProc"),
        "bpe_ta": (test_bpe_variantes_dabpe._ta(cert), None),
    }
    saida = {}
    for nome, (assinado, proc) in xmls.items():
        chave = re.search(rb'Id="BPe([0-9]{44})"', assinado)
        assert chave is not None, nome
        saida[nome] = (chave[1].decode(), assinado.decode("utf-8"), _com_prova(assinado, proc))
    return saida


def _documento_bpe(tenant_id: uuid.UUID, variante: str, chave: str) -> FiscalDocument:
    """O BP-e (ou o TM, ou o TA) do cenário com o XML real e a prova de autorização, na chave do cenário."""
    propria, assinado, autorizado = _processados_bpe()[variante]
    return _documento(
        tenant_id,
        TipoDocumento.BPE,
        chave,
        xml=assinado.replace(propria, chave),
        autorizado=autorizado.replace(propria, chave),
    )


@cache
def _processados() -> dict[TipoDocumento, tuple[str, str]]:
    """Chave e XML autorizado de verdade, montados pelo gerador de cada documento (os dos testes do auxiliar): com eles
    a rota do PDF responde o PDF, e não o mesmo erro para o dono e para quem tem vínculo."""
    from app.certificates.cofre import CertificadoA1
    from app.dce.autorizacao import montar_proc

    from tests import (
        test_dace,
        test_danfag,
        test_danfecom,
        test_danfgas,
        test_nf3e_danf3e,
    )

    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA)
    nf3e = test_nf3e_danf3e._proc(certificado)[1]
    chave_dce, dce = test_dace._xml(certificado, ambiente="2")
    achados = {
        TipoDocumento.NFCOM: test_danfecom._xml(),
        TipoDocumento.NFAG: test_danfag._xml(protocolo=True),
        TipoDocumento.NFGAS: test_danfgas._xml(protocolo=True),
        TipoDocumento.NF3E: nf3e,
        TipoDocumento.DCE: montar_proc(dce, dce_comum.prot_dce(chave_dce).encode()),
    }
    saida = {}
    for tipo, xml in achados.items():
        chave = re.search(rb'Id="[A-Za-z0-9]*?([0-9]{44})"', xml)
        assert chave is not None, tipo
        saida[tipo] = (chave[1].decode(), xml.decode("utf-8"))
    return saida


def _documento_real(tenant_id: uuid.UUID, tipo: TipoDocumento, chave: str) -> FiscalDocument:
    """O documento do cenário com o XML real, na chave do cenário (a UF dela é a dos endpoints cadastrados)."""
    documento = _documento(tenant_id, tipo, chave)
    propria, xml = _processados()[tipo]
    documento.xml_assinado = documento.xml_autorizado = xml.replace(propria, chave)
    protocolo = re.search("<nProt>([0-9]+)</nProt>", xml)
    assert protocolo is not None, tipo
    documento.protocolo = protocolo[1]
    return documento


@pytest.fixture
async def cenario(cliente, app_teste, sessao_db):
    from app.core.resiliencia import registro_padrao

    # Circuito por UF é estado de processo: sem zerar, a falha de um teste abre o circuito e o
    # seguinte nem chega ao autorizador.
    registro_padrao.resetar()
    duble = _sobrescrever_transportes(app_teste)
    for modelo in ("55", "65", "57", "58", "67", "62", "63"):
        for servico in ServicoSefaz:
            sessao_db.add(
                WebserviceSefaz(
                    uf="GO",
                    ambiente="2",
                    modelo=modelo,
                    servico=servico,
                    url="https://homologacao.sefaz.invalida/ws",
                    versao_soap="1.2",
                    versao_layout="4.00",
                    fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                )
            )
    # Eventos da reforma (NT 2026.011, 2.1): autorizados na SVRS, não na UF da chave.
    sessao_db.add(
        WebserviceSefaz(
            uf="RS",
            ambiente="2",
            modelo="55",
            servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
            url="https://homologacao.svrs.invalida/ws",
            versao_soap="1.2",
            versao_layout="1.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            autorizador="SVRS",
        )
    )
    # Manifestação do destinatário (cOrgao 90): Ambiente Nacional, não a UF da chave.
    sessao_db.add(
        WebserviceSefaz(
            uf="AN",
            ambiente="2",
            modelo="55",
            servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
            url="https://homologacao.an.invalida/ws",
            versao_soap="1.2",
            versao_layout="1.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            autorizador="AN",
        )
    )
    sessao_db.add(
        MunicipioNFSe(
            codigo_ibge="5200258",
            nome="Aguas Lindas de Goias",
            uf="GO",
            provedor=ProvedorNFSe.NACIONAL_REST,
            fonte_url="https://servicodados.ibge.gov.br/api/v1/localidades/municipios",
        )
    )
    await sessao_db.commit()

    a = await tenant_com_escopo(cliente)
    b = await tenant_com_escopo(cliente)
    cab_a, cab_b = a["cabecalho"], b["cabecalho"]
    await preparar(cliente, {"api_key": cab_a["X-API-Key"]})
    for cab in (cab_b,):
        enviado = await cliente.post(
            "/v1/me/certificados",
            files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
            data={"senha": SENHA.decode(), "apelido": "a1"},
            headers=cab,
        )
        assert enviado.status_code == 201, enviado.text

    emitida = await cliente.post(
        "/v1/emissoes",
        json={
            "idempotency_key": "bola-0001",
            "valor": "10.00",
            "descricao": "Servico de teste",
            "competencia": COMPETENCIA,
            "data_competencia": f"{COMPETENCIA}-28",
        },
        headers=cab_a,
    )
    assert emitida.status_code == 201, emitida.text
    invoice_id = emitida.json()["invoice_id"]

    certificados = await cliente.get("/v1/me/certificados", headers=cab_a)
    certificado_id = certificados.json()[0]["id"]

    apuracao = await cliente.post(
        "/v1/apuracoes", json={"competencia": COMPETENCIA, "provedor": "man"}, headers=cab_a
    )
    assert apuracao.status_code == 200, apuracao.text

    lote = await cliente.post(
        "/v1/lotes",
        files={"arquivo": ("l.csv", csv_de("bola-lote-001,10.00,Servico,,,"), "text/csv")},
        headers=cab_a,
    )
    assert lote.status_code == 200, lote.text

    laudos = await cliente.get("/v1/tax/audit", params={"trace_id": invoice_id}, headers=cab_a)
    assert laudos.status_code == 200, laudos.text

    aliquota = await cliente.put(
        "/v1/me/aliquotas-ibscbs/2027",
        json={"aliquota_cbs": "0.088", "aliquota_ibs": "0.001", "fonte_ato": "LC 214/2025"},
        headers=cab_a,
    )
    assert aliquota.status_code == 200, aliquota.text
    assert laudos.json()["itens"], "a emissão de A precisa ter laudo para o ataque valer"

    credencial = await cliente.post(
        "/v1/credenciais-municipais",
        json={"codigo_ibge": "5200258", "inscricao_municipal": "12345", "usuario_ws": "u"},
        headers=cab_a,
    )
    assert credencial.status_code == 201, credencial.text

    tenant_a = uuid.UUID(a["tenant"]["id"])
    chave_nfe, chave_nfce, chave_cte = _chave("55", 1), _chave("65", 2), _chave("57", 3)
    chave_mdfe, chave_cteos, chave_nfcom = _chave("58", 4), _chave("67", 6), _chave("62", 7)
    chave_bpe, chave_bpe_tm, chave_bpe_ta = _chave("63", 8), _chave("63", 10), _chave("63", 12)
    chave_nfag = _chave("75", 8)
    chave_nfgas = _chave("76", 9)
    chave_nf3e = _chave("66", 97)
    nf3e = _documento_real(tenant_a, TipoDocumento.NF3E, chave_nf3e)
    chave_dce = _chave("99", 10)
    nfce = _documento(tenant_a, TipoDocumento.NFCE, chave_nfce)
    nfe = _documento(tenant_a, TipoDocumento.NFE, chave_nfe)
    sessao_db.add_all(
        [
            nfe,
            nfce,
            cte := _documento(tenant_a, TipoDocumento.CTE, chave_cte),
            mdfe := _documento(tenant_a, TipoDocumento.MDFE, chave_mdfe),
            cteos := _documento(tenant_a, TipoDocumento.CTE_OS, chave_cteos),
            bpe := _documento_bpe(tenant_a, "bpe", chave_bpe),
            bpe_tm := _documento_bpe(tenant_a, "bpe_tm", chave_bpe_tm),
            bpe_ta := _documento_bpe(tenant_a, "bpe_ta", chave_bpe_ta),
            nfcom := _documento_real(tenant_a, TipoDocumento.NFCOM, chave_nfcom),
            nfag := _documento_real(tenant_a, TipoDocumento.NFAG, chave_nfag),
            nfgas := _documento_real(tenant_a, TipoDocumento.NFGAS, chave_nfgas),
            nf3e,
            dce := _documento_real(tenant_a, TipoDocumento.DCE, chave_dce),
        ]
    )
    await sessao_db.flush()
    sessao_db.add_all(
        [
            DocumentoContingencia(
                tenant_id=tenant_a,
                fiscal_document_id=nfce.id,
                modelo="65",
                chave=chave_nfce,
                tp_emis="9",
                uf="GO",
                ambiente="2",
                autorizador="normal",
                emitido_em=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
                status="pendente",
            ),
            NfceRegularizacao(
                tenant_id=tenant_a,
                fiscal_document_id=nfce.id,
                chave=chave_nfce,
                uf="GO",
                ambiente=AmbienteFiscal.HOMOLOGACAO,
                status=StatusRegularizacao.PENDENTE,
            ),
            NfceCancelamento(
                tenant_id=tenant_a,
                fiscal_document_id=nfce.id,
                chave=chave_nfce,
                justificativa=_JUSTIFICATIVA,
                solicitado_por="a",
                origem="api_key",
                ambiente=AmbienteFiscal.HOMOLOGACAO,
                status=StatusCancelamentoNfce.PENDENTE,
            ),
            NfceConsultaRecibo(
                tenant_id=tenant_a,
                fiscal_document_id=nfce.id,
                chave=chave_nfce,
                recibo="521234567890123",
                status=StatusConsultaReciboNfce.PENDENTE,
            ),
        ]
    )
    # Contrato v2: documento autorizado de A com um cancelamento registrado (XML do evento servido por rota).
    referencia_a = uuid.uuid4().hex
    documento_v2 = DocumentoV2(
        tenant_id=tenant_a,
        modelo="nfe",
        referencia=referencia_a,
        hash_pedido="0" * 64,
        ambiente="homologacao",
        estado="autorizado",
        fiscal_document_id=nfe.id,
        calculo={},
        sequencia_aviso=0,
    )
    referencia_nfce = uuid.uuid4().hex
    nfce_v2 = DocumentoV2(
        tenant_id=tenant_a,
        modelo="nfce",
        referencia=referencia_nfce,
        hash_pedido="0" * 64,
        ambiente="homologacao",
        estado="em_contingencia",
        fiscal_document_id=nfce.id,
        calculo={},
        sequencia_aviso=0,
    )
    referencia_pendente = uuid.uuid4().hex
    pendente_v2 = DocumentoV2(
        tenant_id=tenant_a,
        modelo="nfce",
        referencia=referencia_pendente,
        hash_pedido="0" * 64,
        ambiente="homologacao",
        estado="recebido",
        calculo={},
        sequencia_aviso=0,
    )
    nfe_evento = NfeEvento(
        tenant_id=tenant_a,
        fiscal_document_id=nfe.id,
        tipo_evento="110111",
        sequencia=1,
        cstat="135",
        protocolo_evento="135260000000002",
        xml_evento='<evento xmlns="http://www.portalfiscal.inf.br/nfe" versao="1.00"/>',
        proc_evento=(
            '<retEvento xmlns="http://www.portalfiscal.inf.br/nfe" versao="1.00"><infEvento>'
            "<cStat>135</cStat><nProt>135260000000002</nProt></infEvento></retEvento>"
        ),
    )
    dce_proc = etree.fromstring((dce.xml_autorizado or "").encode())
    dce.xml_assinado = etree.tostring(dce_proc[0]).decode()
    dce_evento = NfeEvento(
        tenant_id=tenant_a,
        fiscal_document_id=dce.id,
        tipo_evento="110111",
        sequencia=1,
        cstat="135",
        protocolo_evento=dce_comum.PROTOCOLO_EVENTO,
        xml_evento="<eventoDCe/>",
        proc_evento=dce_comum.proc_cancelamento(dce),
    )
    entrega_a = WebhookDelivery(
        tenant_id=tenant_a,
        tipo_evento="documento.estado_alterado",
        url_destino="https://erp.example.com/webhook",
        payload={"referencia": referencia_a},
        status=StatusWebhook.FALHOU,
        tentativas=8,
    )
    chave_recebida = _chave("55", 5)
    recebido_a = DocumentoRecebido(
        tenant_id=tenant_a,
        modelo="nfe",
        direcao="recebido",
        cnpj=CNPJ,
        ambiente="2",
        chave=chave_recebida,
        nsu="000000000000001",
        tipo="completo",
        situacao="autorizada",
        xml_completo="<nfeProc/>",
    )
    # A mesma nota na lista da `/v1` da distribuição da NF-e.
    dfe_v1_a = DfeDocumento(
        tenant_id=tenant_a,
        cnpj=CNPJ,
        ambiente="2",
        nsu="000000000000001",
        chave=chave_recebida,
        schema="procNFe_v4.00.xsd",
        xml="<nfeProc/>",
    )
    referencia_nfcom = uuid.uuid4().hex
    nfcom_v2 = DocumentoV2(
        tenant_id=tenant_a,
        modelo="nfcom",
        referencia=referencia_nfcom,
        hash_pedido="0" * 64,
        ambiente="homologacao",
        estado="autorizado",
        fiscal_document_id=nfcom.id,
        calculo={},
        sequencia_aviso=0,
    )
    referencia_nfag = uuid.uuid4().hex
    nfag_v2 = DocumentoV2(
        tenant_id=tenant_a,
        modelo="nfag",
        referencia=referencia_nfag,
        hash_pedido="0" * 64,
        ambiente="homologacao",
        estado="autorizado",
        fiscal_document_id=nfag.id,
        calculo={},
        sequencia_aviso=0,
    )
    referencia_nfgas = uuid.uuid4().hex
    nfgas_v2 = DocumentoV2(
        tenant_id=tenant_a,
        modelo="nfgas",
        referencia=referencia_nfgas,
        hash_pedido="0" * 64,
        ambiente="homologacao",
        estado="autorizado",
        fiscal_document_id=nfgas.id,
        calculo={},
        sequencia_aviso=0,
    )
    referencia_nf3e = uuid.uuid4().hex
    nf3e_v2 = DocumentoV2(
        tenant_id=tenant_a,
        modelo="nf3e",
        referencia=referencia_nf3e,
        hash_pedido="0" * 64,
        ambiente="homologacao",
        estado="autorizado",
        fiscal_document_id=nf3e.id,
        calculo={},
        sequencia_aviso=0,
    )
    # CT-e, CT-e OS, Simplificado, MDF-e e NFS-e no v2. A da NFS-e acha a nota pela fatura da referência.
    referencias = {modelo: uuid.uuid4().hex for modelo in MODELOS_V2_LITERAIS}
    nota = (
        await sessao_db.scalars(
            select(FiscalDocument).where(FiscalDocument.invoice_id == uuid.UUID(invoice_id))
        )
    ).one()
    fatura_v2 = Invoice(
        tenant_id=tenant_a,
        idempotency_key=f"v2:nfse-nacional:{referencias['nfse-nacional']}",
        status=StatusFatura.AUTORIZADA,
        valor_servico="10.00",
        descricao_servico="Servico de teste",
        competencia=COMPETENCIA,
    )
    sessao_db.add(fatura_v2)
    await sessao_db.flush()
    nfse = _documento(tenant_a, TipoDocumento.NFSE, "5200258" + "3" * 43)
    nfse.invoice_id, nfse.xml_autorizado = fatura_v2.id, nota.xml_autorizado
    sessao_db.add(nfse)
    await sessao_db.flush()
    fatura_municipal = Invoice(
        tenant_id=tenant_a,
        idempotency_key=f"v2:nfse-municipal:{referencias['nfse-municipal']}",
        status=StatusFatura.AUTORIZADA,
        valor_servico="10.00",
        descricao_servico="Servico de teste",
        competencia=COMPETENCIA,
    )
    sessao_db.add(fatura_municipal)
    await sessao_db.flush()
    nfse_municipal = _documento(tenant_a, TipoDocumento.NFSE, "NFSE-5200258-1")
    nfse_municipal.invoice_id = fatura_municipal.id
    nfse_municipal.xml_autorizado = (
        "<CompNfse><Nfse><InfNfse><Numero>1</Numero><CodigoVerificacao>A1</CodigoVerificacao>"
        "<DataEmissao>2026-12-10T10:00:00</DataEmissao></InfNfse></Nfse></CompNfse>"
    )
    sessao_db.add(nfse_municipal)
    await sessao_db.flush()
    literais_v2 = [
        DocumentoV2(
            tenant_id=tenant_a,
            modelo=modelo,
            referencia=referencias[modelo],
            hash_pedido="0" * 64,
            ambiente="homologacao",
            estado="autorizado",
            fiscal_document_id=documento.id,
            calculo={},
            sequencia_aviso=0,
        )
        for modelo, documento in (
            ("cte", cte),
            ("cteos", cteos),
            ("cte-simplificado", cte),
            ("mdfe", mdfe),
            ("nfse-nacional", nfse),
            ("nfse-municipal", nfse_municipal),
        )
    ]
    referencia_dce = uuid.uuid4().hex
    dce_v2 = DocumentoV2(
        tenant_id=tenant_a,
        modelo="dce",
        referencia=referencia_dce,
        hash_pedido="0" * 64,
        ambiente="homologacao",
        estado="autorizado",
        fiscal_document_id=dce.id,
        calculo={},
        sequencia_aviso=0,
    )
    chave_mdfe_recebido = _chave("58", 97)
    chave_cte_recebido = _chave("57", 98)
    chave_cteos_recebido = _chave("67", 99)
    recebidos_cte_a = [
        DocumentoRecebido(
            tenant_id=tenant_a,
            modelo="cte",
            direcao="recebido",
            cnpj=CNPJ,
            ambiente="2",
            chave=chave_documento,
            nsu=f"00000000000000{indice}",
            tipo="completo",
            situacao="autorizada",
            xml_completo="<cteProc/>",
        )
        for indice, chave_documento in ((2, chave_cte_recebido), (3, chave_cteos_recebido))
    ]
    recebidos_cte_a.append(
        DocumentoRecebido(
            tenant_id=tenant_a,
            modelo="mdfe",
            direcao="recebido",
            cnpj=CNPJ,
            ambiente="2",
            chave=chave_mdfe_recebido,
            nsu="000000000000004",
            tipo="completo",
            situacao="autorizada",
            xml_completo="<mdfeProc/>",
        )
    )
    lote_rps_a = NfseLoteMunicipal(
        tenant_id=tenant_a,
        idempotency_key="bola-lote-rps-0001",
        codigo_ibge="5200258",
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        numero_lote=1,
        status=StatusLoteMunicipal.ENVIADO,
        protocolo="PROTO-BOLA",
        itens=[
            {"invoice_id": invoice_id, "rps": {"numero": 1, "serie": "A1", "tipo": 1}},
        ],
        payload={},
        prestador={"cnpj": CNPJ, "inscricao_municipal": "12345"},
    )
    referencia_lote = uuid.uuid4().hex
    lote_nfse_v2 = NfseLoteMunicipal(
        tenant_id=tenant_a,
        idempotency_key=f"v2:nfse-municipal:lote:{referencia_lote}",
        codigo_ibge="5200258",
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        numero_lote=2,
        status=StatusLoteMunicipal.PROCESSADO,
        itens=[
            {
                "invoice_id": str(fatura_municipal.id),
                "rps": {"numero": 2, "serie": "A1", "tipo": 1},
            },
        ],
        payload={"hash_pedido": "0" * 64},
        prestador={"cnpj": CNPJ, "inscricao_municipal": "12345"},
    )
    referencia_venda = uuid.uuid4().hex
    from tests.test_vendas import venda as corpo_da_venda

    venda_a = Venda(
        tenant_id=tenant_a,
        referencia=referencia_venda,
        hash_pedido="0" * 64,
        estado="aguardando_gatilho",
        # Um pedido válido, como a rota o grava: com o corpo vazio, a confirmação do pagamento falhava ao lê-lo.
        corpo={**corpo_da_venda(), "referencia": referencia_venda},
    )
    csrt_a = CsrtTenant(tenant_id=tenant_a, uf="PR", id_csrt="01", csrt_selado=b"\x00")
    operacao_a = OperacaoIntegraContador(
        tenant_id=tenant_a,
        chave_idempotencia="bola-integra-0001",
        hash_pedido="0" * 64,
        ambiente="simulacao",
        id_servico="TRANSDECLARACAO11",
        contribuinte=CNPJ,
        periodo_apuracao="202610",
        situacao="indeterminada",
        pedido={},
        antes={},
    )
    referencia_bpe = uuid.uuid4().hex
    bpe_v2 = DocumentoV2(
        tenant_id=tenant_a,
        modelo="bpe",
        referencia=referencia_bpe,
        hash_pedido="0" * 64,
        ambiente="homologacao",
        estado="autorizado",
        fiscal_document_id=bpe.id,
        calculo={},
        sequencia_aviso=0,
    )
    variantes_v2 = {}
    for slug, fiscal in (("bpe-tm", bpe_tm), ("bpe-ta", bpe_ta)):
        variantes_v2[slug] = uuid.uuid4().hex
        sessao_db.add(
            DocumentoV2(
                tenant_id=tenant_a,
                modelo=slug,
                referencia=variantes_v2[slug],
                hash_pedido="0" * 64,
                ambiente="homologacao",
                estado="autorizado",
                fiscal_document_id=fiscal.id,
                calculo={},
                sequencia_aviso=0,
            )
        )
    produtor_a = ProdutorRural(
        tenant_id=tenant_a, serie=920, cpf="52998224725", uf="GO", ie="1234567890"
    )
    exportacao_a = Exportacao(
        tenant_id=tenant_a,
        solicitante="nb_a",
        inicio=datetime(2026, 1, 1, tzinfo=UTC),
        fim=datetime(2026, 12, 31, tzinfo=UTC),
        documentos=["nfe"],
        direcoes=["emitidos"],
        situacoes=["autorizado"],
        incluir_eventos=True,
        hash_pedido="0" * 64,
        estado="concluida",
        etapa="fim",
        corte_em=datetime(2026, 12, 1, tzinfo=UTC),
        partes=1,
        arquivo_bytes=4,
        arquivo_sha256="0" * 64,
        expira_em=datetime(2099, 1, 1, tzinfo=UTC),
    )
    importacao_a = Importacao(
        tenant_id=tenant_a,
        solicitante="nb_a",
        modelo="nfse-nacional",
        ambiente="homologacao",
        emitente={"CNPJ": "11222333000181"},
        municipio="3550308",
        nome_arquivo="notas.csv",
        arquivo_sha256="0" * 64,
        formato="csv",
        codificacao="utf-8",
        separador=";",
        colunas=["referencia"],
        colunas_ignoradas=[],
        linhas_em_branco=0,
        hash_previa="1" * 64,
        total_linhas=0,
        validas=0,
        valor_total_cents=0,
        expira_em=datetime(2099, 1, 1, tzinfo=UTC),
    )
    sessao_db.add_all(
        [
            documento_v2,
            nfce_v2,
            pendente_v2,
            bpe_v2,
            nfcom_v2,
            nfag_v2,
            nfgas_v2,
            dce_v2,
            nfe_evento,
            dce_evento,
            entrega_a,
            recebido_a,
            dfe_v1_a,
            venda_a,
            *recebidos_cte_a,
            csrt_a,
            lote_rps_a,
            lote_nfse_v2,
            NfeManifestacao(
                tenant_id=tenant_a,
                chave=chave_nfe,
                tipo_evento="210210",
                cstat="135",
                protocolo="135260000000003",
                xml_evento="<envEvento/>",
            ),
            NfeEventoRTC(
                tenant_id=tenant_a,
                chave=chave_nfe,
                tipo_evento="112110",
                cstat="135",
                protocolo="135260000000004",
                xml_evento="<envEvento/>",
            ),
            exportacao_a,
            importacao_a,
            operacao_a,
            nf3e_v2,
            *literais_v2,
            produtor_a,
            LogoEmitente(
                tenant_id=produtor_a.tenant_id,
                documento=CNPJ,
                imagem=b"logo-de-a",
                sha256="a" * 64,
                formato="PNG",
                largura=1,
                altura=1,
                bytes_recebidos=1,
            ),
        ]
    )
    await sessao_db.flush()
    sessao_db.add(
        ExportacaoParte(
            exportacao_id=exportacao_a.id, tenant_id=tenant_a, numero=0, dados=b"PK\x05\x06"
        )
    )
    sessao_db.add(
        EventoV2(
            tenant_id=tenant_a,
            documento_id=documento_v2.id,
            tipo="cancelamento",
            idempotencia="evento-de-a-0001",
            hash_pedido="0" * 64,
            estado="registrado",
            nfe_evento_id=nfe_evento.id,
        )
    )
    await sessao_db.commit()

    yield {
        "tenant_a": tenant_a,
        "tenant_b": uuid.UUID(b["tenant"]["id"]),
        "cab_a": cab_a,
        "cab_b": cab_b,
        "autorizador": duble,
        #: recurso -> (identificador de A, identificador que não existe em lugar nenhum)
        "ids": {
            "invoice": (invoice_id, str(uuid.uuid4())),
            "certificado": (certificado_id, str(uuid.uuid4())),
            "credencial": ("5200258", "3550308"),
            "apuracao": (apuracao.json()["id"], str(uuid.uuid4())),
            "lote": (lote.json()["id"], str(uuid.uuid4())),
            "lote_nfse_v2": (referencia_lote, uuid.uuid4().hex),
            "lote_rps": (str(lote_rps_a.id), str(uuid.uuid4())),
            "laudo": (laudos.json()["itens"][0]["id"], str(uuid.uuid4())),
            "trace": (invoice_id, str(uuid.uuid4())),
            "nfe": (chave_nfe, _chave("55", 91)),
            "nfce": (chave_nfce, _chave("65", 92)),
            "cte": (chave_cte, _chave("57", 93)),
            "mdfe": (chave_mdfe, _chave("58", 94)),
            "cteos": (chave_cteos, _chave("67", 97)),
            "bpe": (chave_bpe, _chave("63", 98)),
            "referencia_bpe": (referencia_bpe, uuid.uuid4().hex),
            "bpe_tm": (chave_bpe_tm, _chave("63", 96)),
            "bpe_ta": (chave_bpe_ta, _chave("63", 95)),
            "referencia_bpe_tm": (variantes_v2["bpe-tm"], uuid.uuid4().hex),
            "referencia_bpe_ta": (variantes_v2["bpe-ta"], uuid.uuid4().hex),
            "nfcom": (chave_nfcom, _chave("62", 98)),
            "referencia_nfcom": (referencia_nfcom, uuid.uuid4().hex),
            "nfag": (chave_nfag, _chave("75", 96)),
            "referencia_nfag": (referencia_nfag, uuid.uuid4().hex),
            "nfgas": (chave_nfgas, _chave("76", 95)),
            "referencia_nfgas": (referencia_nfgas, uuid.uuid4().hex),
            "nf3e": (chave_nf3e, _chave("66", 98)),
            "referencia_nf3e": (referencia_nf3e, uuid.uuid4().hex),
            **{
                f"referencia_{modelo}": (referencia, uuid.uuid4().hex)
                for modelo, referencia in referencias.items()
            },
            "dce": (chave_dce, _chave("99", 98)),
            "referencia_dce": (referencia_dce, uuid.uuid4().hex),
            "recibo": ("521234567890123", "529999999999999"),
            "referencia_v2": (referencia_a, uuid.uuid4().hex),
            "referencia_nfce": (referencia_nfce, uuid.uuid4().hex),
            "referencia_pendente": (referencia_pendente, uuid.uuid4().hex),
            "serie_nfe": ("1", "998"),
            "serie_nfse": ("1", "998"),
            "entrega_v2": (str(entrega_a.id), str(uuid.uuid4())),
            "aliquota_ano": ("2027", "2028"),
            "recebido": (chave_recebida, _chave("55", 96)),
            "recebido_cte": (chave_cte_recebido, _chave("57", 95)),
            "recebido_cteos": (chave_cteos_recebido, _chave("67", 95)),
            "recebido_mdfe": (chave_mdfe_recebido, _chave("58", 95)),
            "venda": (referencia_venda, uuid.uuid4().hex),
            "csrt": ("01", "99"),
            "operacao_integra": (str(operacao_a.id), str(uuid.uuid4())),
            "declaracao_pgdasd": ("11222333202610001", "99999999202610001"),
            "das_pgdasd": ("07000000000000001", "07999999999999999"),
            "produtor": ("920", "969"),
            "logo": (CNPJ, "11444777000161"),
            "exportacao": (str(exportacao_a.id), str(uuid.uuid4())),
            "importacao": (str(importacao_a.id), str(uuid.uuid4())),
        },
    }
    registro_padrao.resetar()


async def _chamar(cliente, rota: str, caso: Caso, ident: str, cabecalho: dict[str, str]):
    metodo, molde = rota.split(" ", 1)
    for nome, valor in caso.fixos.items():
        molde = molde.replace(f"{{{nome}}}", valor)
    params = dict(caso.params)
    if caso.na_query:
        params[caso.na_query] = ident
        caminho = molde
    else:
        caminho = re.sub(r"\{[^}]+\}", ident, molde)
    return await cliente.request(
        metodo,
        caminho,
        json=caso.json,
        params=params or None,
        headers={**cabecalho, **caso.cabecalhos},
    )
