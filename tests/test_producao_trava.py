"""Inventário da trava de produção: toda rota e tarefa que transmite com efeito fiscal passa por ela (E9, §11, §14).

Produção é flag desligada por padrão, por tenant, documento e ambiente (`app.core.transmissao.exigir_producao_habilitada`).
Antes deste lote só a NFS-e e o `/v2` a chamavam; NF-e, NFC-e, CT-e, CT-e OS, MDF-e, eventos, inutilização,
contingência e manifestação aceitavam `ambiente` de produção só com o escopo de emissão.

Três travas, para que um lote futuro não reabra o buraco:

1. **Inventário pelo roteador** (`test_toda_rota_que_fala_com_o_autorizador_esta_classificada`): enumera as rotas do
   app vivo que dependem de transporte para o autorizador (o inventário de `test_transporte_inventario.py` e o
   transporte municipal da NFS-e) ou cujo módulo monta adaptador/transporte próprio, e falha se alguma não estiver
   classificada aqui — como travada (com a prova) ou como consulta sem efeito fiscal (com o motivo);
2. **Prova pela API** (`test_producao_sem_habilitacao_recusa_antes_de_tudo`): cada rota `/v1` travada neste módulo
   é chamada em produção por um tenant com escopo completo (inclusive `producao`) e certificado ativo, mas **sem** o
   modelo habilitado. A resposta tem de ser `AMBIENTE_PRODUCAO_NAO_HABILITADO`, sem chamada ao autorizador, sem
   certificado aberto e sem linha nova no banco. O conjunto de rotas provadas aqui tem de ser exatamente o das
   classificadas como "provada aqui";
3. **Tarefas do worker** (`test_toda_tarefa_do_worker_esta_classificada`): cada função registrada no `arq` está
   classificada, e a que transmite chega ao serviço que tem a trava.

Consultas sem efeito fiscal de um documento (situação, recibo, reconciliação) não passam pela habilitação do modelo:
consultar não emite, não cancela nem queima número; a de produção exige o escopo de emissão
(`exigir_escopo_de_consulta`). A que não parte de documento do tenant (status do serviço, distribuição DF-e, MDF-e não
encerrados) passa pela habilitação e pelo escopo `producao`, como no `/v2` (`tests/test_consulta_producao.py`).
"""

from __future__ import annotations

import ast
import inspect
import typing
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from app.api.v1 import admin, emissoes
from app.core.catalogo_erros import CodigoErro
from app.core.modelos_producao import MODELOS_DOCUMENTO
from app.core.transmissao import MODELOS_HABILITAVEIS, modelo_do_codigo
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.documento_recebido import DocumentoRecebido, EventoRecebido
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.nfce_cancelamento import NfceCancelamento
from sqlalchemy import func, select

from notasbr.chave import montar_chave
from tests import cteos_comum, ctesimp_comum, dce_comum, nf3e_comum
from tests.nfe_comum import retorno_nfe
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_transporte_inventario import CONHECIDAS, _dependencias, _rotas_do_app
from tests.test_transporte_isolamento import payload_cte, payload_mdfe

CNPJ = "11222333000181"
ESCOPOS_COMPLETOS = ["leitura", "emissao", "eventos", "producao"]
JUSTIFICATIVA = "Cliente desistiu da compra antes da entrega"

#: Prova de cada rota travada: "aqui" = `test_producao_sem_habilitacao_recusa_antes_de_tudo`; os demais nomes são
#: os testes que já provavam a trava daquela família.
AQUI = "aqui"
PROVA_NFSE = "tests/test_nfse_producao_habilitada.py"
PROVA_BPE = "tests/test_bpe_producao.py"
PROVA_V2 = "tests/test_contrato_v2_credenciais.py (_exigir_producao: habilitação, escopo e 409 até ONB-106)"

#: Rota (`módulo.função`) que transmite com efeito fiscal → (modelo, prova).
TRAVADAS: dict[str, tuple[str, str]] = {
    "nfe_emissao.emitir_nfe": ("nfe", AQUI),
    "nfce.emitir_nfce": ("nfce", AQUI),
    "nfce.gerar_nfce_assinada": ("nfce", AQUI),
    "nfce.cancelar_nfce": ("nfce", AQUI),
    "nfce.regularizar_nfce": ("nfce", AQUI),
    "nfce_substituicao.cancelar_por_substituicao": ("nfce", AQUI),
    "nfe_eventos.cancelar_nfe": ("nfe", AQUI),
    "nfe_eventos.carta_correcao_nfe": ("nfe", AQUI),
    "nfe_inutilizacao.inutilizar_numeracao": ("nfe/nfce", AQUI),
    "nfe_manifestacao.manifestar_chave": ("nfe", AQUI),
    "nfe_eventos_rtc.registrar_evento_rtc": ("nfe", AQUI),
    "contingencia.transmitir": ("modelo da linha", AQUI),
    "contingencia.enviar_epec": ("nfe", AQUI),
    "transportes_transmissao.emitir_cte": ("cte", AQUI),
    "transportes_transmissao.emitir_mdfe": ("mdfe", AQUI),
    "transportes_cteos.emitir_cteos": ("cteos", AQUI),
    "transportes_ctesimp.emitir_cte_simplificado": ("cte", AQUI),
    "transportes_eventos.cancelar_cte": ("cte", AQUI),
    "transportes_eventos.carta_correcao_cte": ("cte", AQUI),
    "transportes_cteos.cancelar_cteos": ("cteos", AQUI),
    "transportes_cteos.carta_correcao_cteos": ("cteos", AQUI),
    "transportes_eventos_mdfe.cancelar_mdfe": ("mdfe", AQUI),
    "transportes_eventos_mdfe.encerrar_mdfe": ("mdfe", AQUI),
    "transportes_eventos_mdfe.incluir_condutor_mdfe": ("mdfe", AQUI),
    "transportes_eventos_mdfe.incluir_dfe_mdfe": ("mdfe", AQUI),
    "transportes_eventos.registro_multimodal_cte": ("cte", AQUI),
    "transportes_eventos.comprovante_entrega_cte": ("cte", AQUI),
    "transportes_eventos.cancelar_comprovante_entrega_cte": ("cte", AQUI),
    "transportes_eventos.insucesso_entrega_cte": ("cte", AQUI),
    "transportes_eventos.cancelar_insucesso_entrega_cte": ("cte", AQUI),
    "transportes_tomador.desacordo_cte": ("cte", AQUI),
    "transportes_tomador.cancelar_desacordo_cte": ("cte", AQUI),
    "transportes_tomador.desacordo_cteos": ("cteos", AQUI),
    "transportes_tomador.cancelar_desacordo_cteos": ("cteos", AQUI),
    "transportes_eventos_mdfe.pagamento_operacao_mdfe": ("mdfe", AQUI),
    "transportes_eventos_mdfe.alteracao_pagamento_mdfe": ("mdfe", AQUI),
    "transportes_eventos_mdfe.confirmacao_servico_mdfe": ("mdfe", AQUI),
    # BP-e (normal, TM e TA): a trava está na rota, antes do certificado, do número, da linha e da rede, e no serviço
    # do evento (pelo ambiente do documento gravado); a prova pela API é `tests/test_bpe_producao.py`.
    "bpe.emitir_bpe": ("bpe", PROVA_BPE),
    "bpe.registrar_evento_bpe": ("bpe", PROVA_BPE),
    "bpe_variantes.emitir": ("bpe-tm/bpe-ta", PROVA_BPE),
    "bpe_variantes.registrar_evento": ("bpe-tm/bpe-ta", PROVA_BPE),
    # `/v2/bpe*`: `exigir_ambiente` → `_exigir_producao` (409 até a homologação real) e, no evento, o serviço.
    "v2.bpe.emitir": ("bpe/bpe-tm/bpe-ta", PROVA_V2),
    "v2.bpe.pedir_evento": ("bpe/bpe-tm/bpe-ta", PROVA_BPE),
    "nf3e.emitir_nf3e": ("nf3e", AQUI),
    "nf3e.cancelar_nf3e": ("nf3e", AQUI),
    "dce.emitir_dce": ("dce", AQUI),
    "dce.cancelar_dce": ("dce", AQUI),
    # NFS-e: a trava está no serviço (`servico.emitir`, `cancelamento`, `eventos`).
    "emissoes.emitir": ("nfse-nacional/nfse-municipal", PROVA_NFSE),
    "emissoes.cancelar_emissao": ("nfse-nacional/nfse-municipal", PROVA_NFSE),
    "emissoes.registrar_evento": ("nfse-nacional", PROVA_NFSE),
    # Substituição cancela uma nota e gera outra: trava em `substituicao.substituir` (nacional) e
    # `substituicao_municipal.substituir` (SubstituirNfse), pelo documento substituído.
    "emissoes_substituicao.substituir_nfse": ("nfse-nacional/nfse-municipal", PROVA_NFSE),
    # Lote ABRASF (RecepcionarLoteRps): trava em `lote_municipal.enviar`, antes do certificado e do número.
    "nfse_lotes_rps.enviar_lote": ("nfse-municipal", PROVA_NFSE),
    # Lote e integrações gravam a fatura sem `ambiente` (homologação) e emitem por `servico.emitir`, que tem a
    # trava: se um dia aceitarem produção, a recusa já está no caminho (`test_o_lote_chega_ao_servico_com_a_trava`).
    "lotes.criar_lote": ("nfse-nacional/nfse-municipal", "servico.emitir"),
    "integracoes.dz23_venda": ("nfse-nacional/nfse-municipal", "servico.emitir"),
    "integracoes.brizu_atendimento": ("nfse-nacional/nfse-municipal", "servico.emitir"),
    # Contrato v2: `exigir_ambiente` → `_exigir_producao` (habilitação, escopo e 409 até a homologação real).
    "documentos.emitir_documento": ("v2", PROVA_V2),
    "operacoes.inutilizar_faixa": ("v2", PROVA_V2),
    "recebidos.manifestar": ("v2", PROVA_V2),
    "recebidos_eventos.pedir_evento": (
        "v2",
        "tests/test_onb_desacordo_pela_rota.py::test_onb_142_recusas_locais_nao_enviam_nem_gravam",
    ),
    "vendas.registrar_venda": ("v2", "test_vendas_chegam_as_travas_da_emissao"),
    "vendas.confirmar_pagamento": ("v2", "test_vendas_chegam_as_travas_da_emissao"),
    # Evento v2 age sobre documento v2 gravado; documento v2 de produção não nasce enquanto `_exigir_producao`
    # responde 409 (ONB-106).
    "documentos.pedir_evento": ("v2", "test_v2_so_aceita_producao_com_trava_nos_eventos"),
    # CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional no v2: a mesma recusa na emissão; nos eventos, a trava do
    # serviço da v1 que eles chamam (`evento_registro`, `mdfe.evento_servico`, `cancelamento`, `eventos`).
    "v2.transportes.emitir": ("v2", "test_v2_de_transporte_e_nfse_chega_as_travas"),
    "v2.transportes.pedir_evento": ("v2", "test_v2_de_transporte_e_nfse_chega_as_travas"),
    "nfse.emitir_nfse_v2": ("v2", "test_v2_de_transporte_e_nfse_chega_as_travas"),
    "nfse.substituir_nfse_v2": ("v2", "test_v2_de_transporte_e_nfse_chega_as_travas"),
    "nfse.pedir_evento_nfse_v2": ("v2", "test_v2_de_transporte_e_nfse_chega_as_travas"),
    **{
        rota: ("v2", "test_v2_de_transporte_e_nfse_chega_as_travas")
        for rota in (
            "v2.nfse_municipal.emitir_nfse_municipal_v2",
            "v2.nfse_municipal.pedir_evento_nfse_municipal_v2",
            "v2.nfse_municipal.substituir_nfse_municipal_v2",
            "nfse_municipal_lotes.enviar_lote_nfse_v2",
        )
    },
    # Importação em lote: a prévia chama `exigir_ambiente` antes de ler o arquivo, e a confirmação só alcança prévia
    # gravada; a emissão de cada linha é a da rota unitária, com a trava dela.
    "importacoes.criar_importacao": (
        "nfse-nacional/nfse-municipal",
        "tests/test_importacao_previa.py::test_ambiente_e_escopo_iguais_aos_da_emissao",
    ),
    "importacoes.confirmar_importacao": (
        "nfse-nacional/nfse-municipal",
        "tests/test_importacao_emissao.py::test_producao_nao_passa_pela_confirmacao_nem_pelo_worker",
    ),
    # NFCom, NFAg e NFGás (núcleo `app.dfe_servicos`): a v1 prova aqui; a v2 pelo mesmo caminho do contrato v2.
    **{
        rota: (slug, AQUI)
        for slug in ("nfcom", "nfag", "nfgas")
        for rota in (
            f"{slug}.emitir_{slug}",
            f"{slug}.cancelar_{slug}",
            f"{slug}.vincular_pagamento_{slug}",
        )
    },
    # O 110301 só existe sobre vinculação registrada (Q05, 409 antes de tudo): a trava está no mesmo
    # `vinculacao._registrar` do 110300, provado aqui pela rota.
    **{
        f"{slug}.cancelar_vinculacao_{slug}": (slug, "test_nucleo_dfe_v2_chega_as_travas")
        for slug in ("nfcom", "nfag", "nfgas")
    },
    **{
        f"v2.{slug}.{funcao}": (slug, "test_nucleo_dfe_v2_chega_as_travas")
        for slug in ("nfcom", "nfag", "nfgas")
        for funcao in ("emitir", "pedir_evento")
    },
    "v2.nf3e.emitir_nf3e": ("v2", PROVA_V2),
    "v2.nf3e.pedir_evento_nf3e": ("v2", "tests/test_nf3e_regras_comuns.py"),
    "v2.dce.emitir": ("v2", PROVA_V2),
    "v2.contingencia.regularizar": ("modelo da linha", "tests/test_v2_contingencia_nfe.py"),
    "v2.dce.pedir_evento": ("v2", "tests/test_dce_regras_comuns.py"),
}

#: Rota que fala com o autorizador, mas sem efeito fiscal → motivo.
SEM_EFEITO_FISCAL: dict[str, str] = {
    "nfe_emissao.status_nfe": "status do serviço: consulta (produção: habilitação e escopo)",
    "dce.status_dce": "status do serviço: consulta (produção: habilitação e escopo)",
    "dce.consultar_dce": "consulta a chave e grava o veredito com prova (produção exige escopo de emissão)",
    "v2.dce.reconsultar": "consulta a chave e grava o veredito com prova (produção exige escopo de emissão)",
    "v2.dce.reconsultar_evento": "consulta a chave e grava o evento com prova; nunca reenvia",
    "nfe_consulta.situacao_nfe": "situação da NF-e: consulta (produção exige escopo de emissão)",
    "nfe_consulta.reconciliar_nfe": "consulta a chave e grava o veredito local; não emite nem cancela",
    "nfce.situacao_nfce": "situação da NFC-e: consulta",
    "nfce.reconciliar_nfce": "consulta a chave e grava o veredito local",
    "nf3e.consultar_nf3e": "consulta a chave e grava o veredito com prova (produção exige escopo de emissão)",
    "v2.nf3e.reconsultar_nf3e": "consulta a chave e grava o veredito com prova (produção exige escopo de emissão)",
    "v2.nf3e.reconsultar_evento_nf3e": "consulta a chave e grava o evento com prova; nunca reenvia",
    "nfe_recibo.consultar_recibo": "recibo do lote: consulta",
    "nfe_dfe.consultar_dfe": "distribuição DF-e: leitura do que já existe no AN (produção: habilitação e escopo)",
    "transportes_consulta.consultar_por_chave": "situação de CT-e/MDF-e: consulta (produção exige escopo de emissão)",
    "transportes_status.consultar_status_transporte": "status do serviço: consulta (produção: habilitação e escopo)",
    "v2.transportes.mdfe_nao_encerrados": "consulta de MDF-e não encerrados pelo `/v2` (produção: `exigir_ambiente`)",
    "transportes_mdfe_nao_encerrados.consultar_nao_encerrados": "consulta de MDF-e não encerrados (produção: habilitação e escopo)",
    "transportes_mdfe_dfe.consultar_distribuicao": "distribuição DF-e do MDF-e: leitura (produção: habilitação e escopo)",
    "emissoes.reconciliar_emissao": "NFS-e: consulta pelo id da DPS (a régua de origem desta decisão)",
    "nfse_lotes_rps.consultar_lote": (
        "ConsultarLoteRps/ConsultarNfsePorRps do lote já enviado (que passou pela trava): grava as notas que o "
        "município já gerou; não reenvia RPS, não cancela nem numera"
    ),
    "v2.nfse_municipal.reconsultar_nfse_municipal_v2": (
        "pergunta ao município pelo RPS, pelo lote ou pela nota antiga e grava o veredito; nunca reenvia"
    ),
    "v2.nfse_municipal.reconsultar_evento_nfse_municipal_v2": (
        "pergunta ao município se a nota está cancelada e grava o veredito; nunca reenvia"
    ),
    "nfse_municipal_lotes.reconsultar_lote_nfse_v2": (
        "ConsultarLoteRps/ConsultarNfsePorRps do lote já enviado: grava o veredito; nunca reenvia"
    ),
    "nfse_municipal.consultar_prestadas": (
        "ConsultarNfseServicoPrestado: leitura (produção exige escopo de emissão, `exigir_escopo_de_consulta`)"
    ),
    "nfse_municipal.consultar_tomadas": (
        "ConsultarNfseServicoTomado: leitura (produção exige escopo de emissão, `exigir_escopo_de_consulta`)"
    ),
    "nfse_municipal.consultar_faixa": (
        "ConsultarNfsePorFaixa: leitura (produção exige escopo de emissão, `exigir_escopo_de_consulta`)"
    ),
    "emissoes.consultar_emissao": "leitura local",
    "emissoes.listar_emissoes": "leitura local",
    "emissoes.baixar_danfse": "representação local",
    "emissoes.baixar_representacao": "representação local",
    "emissoes.motivos_de_cancelamento": "catálogo",
    "emissoes.tipos_de_evento": "catálogo",
    "emissoes.eventos_disponiveis": "catálogo",
    "lotes.listar_lotes": "leitura local",
    "lotes.detalhar_lote": "leitura local",
    "lotes.configurar_webhook": "configuração de webhook do tenant",
    "lotes.ver_webhook": "leitura local",
    "lotes.confirmar_rotacao_webhook": "configuração de webhook do tenant",
    "lotes.listar_entregas": "leitura local",
    "bpe.status_bpe": "status do serviço do BP-e: consulta (produção: habilitação e escopo)",
    "bpe.consultar_bpe": "situação do BP-e: consulta (produção exige escopo de emissão, `exigir_escopo_de_consulta`)",
    "bpe_variantes.consultar": "situação do BP-e TM/TA: consulta (produção exige escopo de emissão)",
    "v2.bpe.reconsultar": "consulta a situação do BP-e v2 gravado (produção exige escopo de emissão)",
    "documentos.reconsultar_documento": "consulta a situação do documento v2 gravado",
    "documentos.reconsultar_evento": "consulta a situação do evento v2 gravado",
    "operacoes.status_servico": "status do serviço: consulta",
    "v2.transportes.reconsultar": "v2 de transporte: consulta a chave do documento gravado; nunca reenvia",
    "v2.transportes.reconsultar_evento": "v2 de transporte: lê a prova do evento na consulta da chave; nunca reenvia",
    "nfse.reconsultar_nfse_v2": "v2 da NFS-e: consulta a DPS gravada; nunca reenvia",
    "nfse.reconsultar_evento_nfse_v2": "v2 da NFS-e: consulta o evento na SEFIN; nunca reenvia",
    "nfse.consultar_nfse_v2": "leitura local",
    "nfse.xml_nfse_v2": "leitura local",
    "nfse.pdf_nfse_v2": "representação local",
    "nfse.listar_eventos_nfse_v2": "leitura local",
    "nfse.xml_evento_nfse_v2": "leitura local",
    "recebidos.sincronizar": "distribuição DF-e: leitura",
    "recebidos_eventos.reconsultar_evento": "lê a prova do evento do tomador na consulta da chave; nunca reenvia",
    **{
        rota: motivo
        for slug in ("nfcom", "nfag", "nfgas")
        for rota, motivo in (
            (
                f"{slug}.consultar_{slug}",
                "consulta a chave e grava o veredito local (escopo de transmissão)",
            ),
            (
                f"{slug}.status_{slug}",
                "status do serviço: consulta (produção: habilitação e escopo)",
            ),
            (f"v2.{slug}.reconsultar", "consulta a situação do documento v2 gravado"),
            (f"v2.{slug}.status_servico", "status do serviço: consulta"),
        )
    },
}

#: Rotas travadas que o detector não vê (geram documento de produção sem falar com o autorizador).
FORA_DO_DETECTOR = {
    "nfce.gerar_nfce_assinada",
    # A importação em lote não monta transporte: quem fala com a autoridade é o worker (`processar_importacoes`).
    "importacoes.criar_importacao",
    "importacoes.confirmar_importacao",
}

#: Tarefas do worker (`WorkerSettings.functions` e `cron_jobs`) → o que fazem com o autorizador.
TAREFAS: dict[str, str] = {
    "ping": "sem autorizador",
    "heartbeat": "sem autorizador",
    "entregar_webhooks": "sem autorizador",
    "avisar_certificados_vencendo": "sem autorizador",
    "avisar_prazos_de_contingencia": "sem autorizador",
    "avisar_lacunas_de_numeracao": "sem autorizador",
    "reconciliar_emissao_pendentes": "consulta da NFS-e pendente (sem efeito fiscal)",
    "processar_exportacoes": "sem autorizador: monta o ZIP com o XML já guardado",
    "expirar_exportacoes": "sem autorizador",
    "processar_importacoes": (
        "transmite as linhas da importação em lote: `processamento._emitir` chama a emissão unitária do /v2, com "
        "`exigir_ambiente` (tests/test_importacao_emissao.py)"
    ),
    "processar_lote": "transmite: `lote_service.processar` → `servico.emitir` (trava; hoje só homologação)",
    "regularizar_nfce_offline": (
        "transmite a NFC-e off-line: `regularizacao_nfce._uma` chama `exigir_producao_habilitada` antes da rede "
        "(tests/test_nfce_regularizacao_worker.py)"
    ),
    "regularizar_contingencia_v2": (
        "transmite a contingência do /v2: `dar_um_passo` → `transmitir_linha` e `enviar_epec_da_linha`, que chamam "
        "`exigir_producao_habilitada` antes da rede (tests/test_v2_contingencia_worker.py)"
    ),
}

_MODULOS_QUE_MONTAM_TRANSPORTE = ("app.nfse.adapter", "app.nfse.factory")


def _nome(funcao) -> str:
    """`módulo.função`; módulo do /v2 com homônimo no /v1 (`nf3e`, `dce`) leva o prefixo `v2.`, para um não esconder o
    outro no inventário."""
    import importlib.util

    modulo = funcao.__module__.rsplit(".", 1)[-1]
    if funcao.__module__.startswith("app.api.v2.") and importlib.util.find_spec(
        f"app.api.v1.{modulo}"
    ):
        modulo = f"v2.{modulo}"
    return f"{modulo}.{funcao.__name__}"


def _modulo_monta_transporte(nome: str) -> bool:
    import importlib

    arvore = ast.parse(inspect.getsource(importlib.import_module(nome)))
    for no in ast.walk(arvore):
        if isinstance(no, ast.ImportFrom) and no.module in _MODULOS_QUE_MONTAM_TRANSPORTE:
            return True
        if (
            isinstance(no, ast.Call)
            and isinstance(no.func, ast.Name)
            and no.func.id == "TransporteHTTP"
        ):
            return True
    return False


def _rotas_que_falam_com_o_autorizador() -> set[str]:
    dependencias = set(CONHECIDAS) | {emissoes.obter_transporte_municipal}
    achadas: set[str] = set()
    for rota in _rotas_do_app():
        usa = any(funcao in dependencias for funcao in _dependencias(rota.dependant))
        if usa or _modulo_monta_transporte(rota.endpoint.__module__):
            achadas.add(_nome(rota.endpoint))
    return achadas


# ------------------------------------------------------------------------------------------------ inventário
def test_toda_rota_que_fala_com_o_autorizador_esta_classificada() -> None:
    achadas = _rotas_que_falam_com_o_autorizador()
    classificadas = set(TRAVADAS) | set(SEM_EFEITO_FISCAL)
    sem_decisao = sorted(achadas - classificadas)
    assert not sem_decisao, (
        "rota que fala com o autorizador sem decisão de produção — passe por "
        f"`exigir_producao_habilitada` e classifique em tests/test_producao_trava.py: {sem_decisao}"
    )
    # O inventário não envelhece em silêncio: cada classificada ainda existe (e quem o detector não vê é declarado).
    assert classificadas - FORA_DO_DETECTOR == achadas
    assert not set(TRAVADAS) & set(SEM_EFEITO_FISCAL)


def test_toda_tarefa_do_worker_esta_classificada() -> None:
    from app.worker.main import WorkerSettings

    registradas = {funcao.__name__ for funcao in WorkerSettings.functions} | {
        job.coroutine.__name__ for job in WorkerSettings.cron_jobs
    }
    assert registradas == set(TAREFAS)


def _chama(funcao, alvo: str) -> bool:
    return any(
        isinstance(no, ast.Call)
        and (
            (isinstance(no.func, ast.Name) and no.func.id == alvo)
            or (isinstance(no.func, ast.Attribute) and no.func.attr == alvo)
        )
        for no in ast.walk(ast.parse(inspect.getsource(funcao).lstrip()))
    )


def test_o_lote_chega_ao_servico_com_a_trava() -> None:
    """`processar_lote` (worker) e `POST /v1/lotes` → `lote_service.processar` → `servico.emitir`, com a trava; as
    integrações chamam `servico.emitir` direto."""
    from app.api.v1 import integracoes
    from app.batches import service as lote_service
    from app.nfse import servico
    from app.worker import main

    assert _chama(main.processar_lote, "processar")
    assert _chama(lote_service._processar_linha, "emitir")
    assert _chama(integracoes._processar, "emitir")
    assert _chama(servico.emitir, "exigir_producao_habilitada")
    assert _chama(servico._retomar, "exigir_producao_habilitada")


def test_a_regularizacao_da_nfce_chega_a_trava() -> None:
    """`regularizar_nfce_offline` (worker) → `processar_pendentes` → `_uma`, que confere a trava antes da rede."""
    from app.contingencia import regularizacao_nfce
    from app.worker import main

    assert _chama(main.regularizar_nfce_offline, "processar_pendentes")
    assert _chama(regularizacao_nfce.processar_pendentes, "_uma")
    assert _chama(regularizacao_nfce._uma, "exigir_producao_habilitada")
    assert _chama(regularizacao_nfce._uma, "exigir_escopo_de_emissao")


def test_a_regularizacao_do_v2_chega_a_trava() -> None:
    from app.api.v1 import contingencia as rotas_v1
    from app.api.v2 import contingencia
    from app.contingencia import regularizacao_v2
    from app.worker import main

    assert _chama(main.regularizar_contingencia_v2, "processar_pendentes")
    assert _chama(regularizacao_v2.processar_pendentes, "exigir_escopo_de_emissao")
    assert _chama(regularizacao_v2.processar_pendentes, "dar_um_passo")
    assert _chama(contingencia.regularizar, "dar_um_passo")
    for passo in ("transmitir_linha", "enviar_epec_da_linha"):
        assert _chama(contingencia.dar_um_passo, passo)
        assert _chama(getattr(rotas_v1, passo), "exigir_producao_habilitada")


def test_substituicao_lote_rps_e_consultas_abrasf_chegam_as_travas() -> None:
    """A prova pela rota está em `tests/test_nfse_producao_habilitada.py`; aqui, o caminho de cada rota até a trava:
    a substituição (nacional e municipal) e o lote de RPS em `exigir_producao_habilitada`, as consultas ABRASF em
    `exigir_escopo_de_consulta`."""
    from app.api.v1 import emissoes_substituicao, nfse_lotes_rps, nfse_municipal
    from app.nfse import consulta_municipal, lote_municipal, substituicao, substituicao_municipal

    assert _chama(emissoes_substituicao.substituir_nfse, "substituir")
    assert _chama(emissoes_substituicao.substituir_nfse, "substituir_municipal")
    assert _chama(nfse_municipal.substituir_municipal, "substituir")
    assert _chama(substituicao.substituir, "exigir_producao_habilitada")
    assert _chama(substituicao_municipal.substituir, "exigir_producao_habilitada")
    assert _chama(nfse_lotes_rps.enviar_lote, "transmitir")
    assert _chama(nfse_lotes_rps.transmitir, "enviar")
    assert _chama(lote_municipal.enviar, "exigir_producao_habilitada")
    assert _chama(nfse_municipal._consultar, "preparar")
    assert _chama(consulta_municipal.preparar, "exigir_escopo_de_consulta")


def test_vendas_chegam_as_travas_da_emissao() -> None:
    """`registrar_venda` e `confirmar_pagamento` → `_disparar` → `_emitir` → `documentos.emitir_documento`
    (`exigir_ambiente` → `_exigir_producao`) ou `emissoes.emitir_nfse` → `_transmitir` → `servico.emitir` (trava da NFS-e)."""
    from app.api.v1 import emissoes as rota_nfse
    from app.api.v2 import documentos, vendas
    from app.nfse import servico

    assert _chama(vendas.registrar_venda, "_disparar")
    assert _chama(vendas.confirmar_pagamento, "_disparar")
    assert _chama(vendas._disparar, "_emitir")
    assert _chama(vendas._emitir, "emitir_documento")
    assert _chama(vendas._emitir, "emitir_nfse")
    # `exigir_ambiente` é público desde o núcleo dos DF-e de serviços (as rotas da NFCom, NFAg e NFGás o usam).
    assert _chama(documentos.emitir_documento, "exigir_ambiente")
    assert _chama(documentos.exigir_ambiente, "_exigir_producao")
    assert _chama(rota_nfse.emitir_nfse, "_transmitir")
    assert _chama(rota_nfse._transmitir, "emitir")
    assert _chama(servico.emitir, "exigir_producao_habilitada")
    assert _chama(servico._retomar, "exigir_producao_habilitada")


def test_v2_de_transporte_e_nfse_chega_as_travas() -> None:
    """Emissão: `_exigir_ambiente` e, dentro do fluxo da v1, `exigir_producao_habilitada`. Evento: a trava do serviço."""
    from app.api.v1 import nfse_lotes_rps, transportes_transmissao
    from app.api.v2 import nfse, nfse_municipal, nfse_municipal_lotes, transportes
    from app.cte import evento_registro
    from app.mdfe import evento_servico
    from app.nfse import cancelamento, eventos, substituicao

    assert _chama(transportes._emitir, "exigir_ambiente")
    assert _chama(transportes_transmissao._fluxo, "exigir_producao_habilitada")
    assert _chama(transportes._pedir_evento, "registrar_evento")
    assert _chama(evento_registro.registrar, "exigir_producao_habilitada")
    assert _chama(evento_servico.registrar, "exigir_producao_habilitada")
    assert _chama(nfse.aceitar, "exigir_ambiente")
    for emitir, servico in (
        (nfse.emitir_nfse_v2, "emitir_nfse"),
        (nfse_municipal.emitir_nfse_municipal_v2, "emitir_nfse"),
        (nfse_municipal.substituir_nfse_municipal_v2, "substituir_municipal"),
    ):
        assert _chama(emitir, "aceitar")
        assert _chama(emitir, servico)
    assert _chama(nfse_municipal_lotes.enviar_lote_nfse_v2, "exigir_ambiente")
    assert _chama(nfse_municipal_lotes.enviar_lote_nfse_v2, "transmitir")
    assert _chama(nfse_lotes_rps.transmitir, "enviar")
    for pedir in (nfse.pedir_evento_nfse_v2, nfse_municipal.pedir_evento_nfse_municipal_v2):
        assert _chama(pedir, "pedir_evento")
    assert _chama(nfse.pedir_evento, "cancelar_emissao")
    assert _chama(nfse.pedir_evento, "registrar_evento")
    assert _chama(nfse.substituir_nfse_v2, "exigir_ambiente")
    assert _chama(nfse.substituir_nfse_v2, "substituir_nfse")
    assert _chama(substituicao.substituir, "exigir_producao_habilitada")
    assert _chama(cancelamento.cancelar, "exigir_producao_habilitada")
    assert _chama(eventos.registrar, "exigir_producao_habilitada")


def test_nucleo_dfe_v2_chega_as_travas() -> None:
    """NFCom, NFAg e NFGás no /v2: a emissão passa por `exigir_ambiente` (→ `_exigir_producao`) e o evento chama
    `exigir_producao_habilitada`, para o dia em que o /v2 emitir em produção."""
    from app.api.v2 import documentos
    from app.dfe_servicos import v2, vinculacao

    assert _chama(v2.emitir, "exigir_ambiente")
    assert _chama(vinculacao.cancelar_vinculacao, "_registrar")
    assert _chama(vinculacao._registrar, "exigir_producao_habilitada")
    assert _chama(documentos.exigir_ambiente, "_exigir_producao")
    assert _chama(v2.pedir_evento, "exigir_producao_habilitada")


def test_v2_so_aceita_producao_com_trava_nos_eventos() -> None:
    """Hoje `_exigir_producao` recusa toda produção do /v2 (409 até a homologação real, ONB-106), então não existe
    documento v2 de produção sobre o qual pedir evento. No dia em que a /v2 passar a aceitar produção, este teste
    falha se `pedir_evento` não chamar `exigir_producao_habilitada`."""
    from types import SimpleNamespace

    from app.api.v2 import documentos
    from app.contrato_v2.modelos import ModeloV2
    from app.core.catalogo_erros import ErroDeCliente

    habilitado = SimpleNamespace(
        producao_modelos=list(MODELOS_HABILITAVEIS), api_key_escopos=["producao"]
    )
    habilitaveis = [modelo for modelo in ModeloV2 if str(modelo) in MODELOS_HABILITAVEIS]
    recusas = []
    for modelo in habilitaveis:
        try:
            documentos._exigir_producao(habilitado, modelo)
        except ErroDeCliente as exc:
            recusas.append(exc.codigo)
    aceita_producao = recusas != [CodigoErro.CAPACIDADE_INDISPONIVEL] * len(habilitaveis)
    assert not aceita_producao or _chama(documentos.pedir_evento, "exigir_producao_habilitada")


# --------------------------------------------------------------------------------------------- slugs e admin
def test_slugs_sao_os_do_modelo_v2_e_os_do_admin() -> None:
    from app.contrato_v2.modelos import ModeloV2

    # O Integra Contador não é documento do /v2: habilita as chamadas ao Serpro (ADR 0042).
    assert set(MODELOS_HABILITAVEIS) - set(MODELOS_DOCUMENTO) == {"integra-contador"}
    assert set(MODELOS_DOCUMENTO) <= {str(modelo) for modelo in ModeloV2}
    campo = admin.ProducaoIn.model_fields["modelos"]
    (literal,) = typing.get_args(campo.annotation)
    assert typing.get_args(literal) == MODELOS_HABILITAVEIS
    assert admin.ProducaoIn.model_json_schema()["properties"]["modelos"]["maxItems"] == len(
        MODELOS_HABILITAVEIS
    )


def test_todo_modelo_com_motor_pode_ser_habilitado() -> None:
    """Documento novo com motor (NFCom, NF3e, BP-e...) entra na lista única, ou não haveria como ligar a produção."""
    from app.contrato_v2.modelos import MODELOS

    com_motor = {m.modelo_de_producao for m in MODELOS.values() if m.motor_v1 or m.motor_v2}
    assert com_motor <= set(MODELOS_HABILITAVEIS), com_motor - set(MODELOS_HABILITAVEIS)


def test_catalogo_orienta_com_a_mesma_lista() -> None:
    from app.core.catalogo_erros import CATALOGO

    orientacao = CATALOGO[CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO].proxima_acao or ""
    assert f"({', '.join(MODELOS_HABILITAVEIS)})" in orientacao


@pytest.mark.parametrize(
    ("codigo", "slug"),
    [
        ("55", "nfe"),
        ("65", "nfce"),
        ("57", "cte"),
        ("67", "cteos"),
        ("58", "mdfe"),
        ("63", "bpe"),
        ("66", "nf3e"),
        ("99", "dce"),
        ("98", "98"),
    ],
)
def test_modelo_do_codigo(codigo: str, slug: str) -> None:
    """Código fora da tabela volta cru: nenhum slug habilitável coincide com ele (falha fechada)."""
    assert modelo_do_codigo(codigo) == slug


# ------------------------------------------------------------------------------------------- prova pela API
def _chave(modelo: str, numero: int, tp_emis: str = "1") -> str:
    return montar_chave(
        c_uf="52",
        aamm="2612",
        cnpj=CNPJ,
        modelo=modelo,
        serie="1",
        numero=str(numero),
        tp_emis=tp_emis,
        c_nf=f"{numero:08d}",
    )


CHAVES = {
    "dce": _chave("99", 8),
    "nfe": _chave("55", 1),
    "cte": _chave("57", 2),
    "cteos": _chave("67", 3),
    "mdfe": _chave("58", 4),
    "nfce_offline": _chave("65", 5, "9"),
    "nfe_epec": _chave("55", 6, "4"),
    "nfce": _chave("65", 7),
    "nfcom": _chave("62", 8),
    "nfag": _chave("75", 9),
    "nfgas": _chave("76", 10),
    "nf3e": _chave("66", 8),
}

_NFCE = {
    **PEDIDO,
    "modelo": "65",
    "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
    "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
    "ambiente": "1",
}

_ENTREGA = {
    "data_hora": "2020-01-02T10:00:00-03:00",
    "documento_recebedor": "12345678",
    "nome_recebedor": "RECEBEDOR TESTE",
    "imagem_base64": "aW1hZ2Vt",
    "data_hora_hash": "2020-01-02T10:05:00-03:00",
}
_PAGAMENTO = {
    "cnpj": CNPJ,
    "componentes": [{"tipo": "04", "valor": "10.00"}],
    "valor_contrato": "10.00",
    "forma_pagamento": "0",
    "pix": "chave-pix-do-frete",
}

_PGTO_DFE = {
    "nPag": 1,
    "idTransacao": "PIX-0001",
    "tpMeioPgto": "17",
    "CNPJReceb": CNPJ,
    "CNPJBasePSP": "00000000",
}


def _corpo_dfe(slug: str) -> dict[str, Any]:
    """Pedido v1 da NFCom, da NFAg ou da NFGás (o mesmo dos testes de cada documento)."""
    import importlib

    comum = importlib.import_module(f"tests.{slug}_comum")
    return {"serie": 1, "emitente": comum.emitente(), "documento": comum.documento()}


#: Rota → (método, caminho, corpo). Todas em produção.
PEDIDOS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "nfe_emissao.emitir_nfe": ("POST", "/v1/nfe/emitir", {**PEDIDO, "ambiente": "1"}),
    "nfce.emitir_nfce": ("POST", "/v1/nfce/emitir", _NFCE),
    "nfce.gerar_nfce_assinada": ("POST", "/v1/nfce/gerar", _NFCE),
    "nfe_eventos.cancelar_nfe": (
        "POST",
        f"/v1/nfe/{CHAVES['nfe']}/cancelar",
        {"justificativa": JUSTIFICATIVA},
    ),
    "nfce.regularizar_nfce": (
        "POST",
        f"/v1/nfce/{CHAVES['nfce_offline']}/regularizacao?uf=GO",
        {},
    ),
    "nfce.cancelar_nfce": (
        "POST",
        f"/v1/nfce/{CHAVES['nfce']}/cancelamento",
        {"justificativa": JUSTIFICATIVA},
    ),
    "nfce_substituicao.cancelar_por_substituicao": (
        "POST",
        f"/v1/nfce/{CHAVES['nfce']}/cancelamento-substituicao",
        {"justificativa": JUSTIFICATIVA, "chave_substituta": CHAVES["nfce_offline"]},
    ),
    "nfe_eventos.carta_correcao_nfe": (
        "POST",
        f"/v1/nfe/{CHAVES['nfe']}/carta-correcao",
        {"correcao": "Corrigir o endereco de entrega para Rua B, 200"},
    ),
    "nfe_inutilizacao.inutilizar_numeracao": (
        "POST",
        "/v1/nfe/inutilizacao",
        {
            "uf": "GO",
            "ano": "26",
            "serie": 1,
            "numero_inicial": 10,
            "numero_final": 12,
            "justificativa": "Falha de energia durante a emissao",
            "ambiente": "producao",
        },
    ),
    "nfe_manifestacao.manifestar_chave": (
        "POST",
        f"/v1/nfe/{CHAVES['nfe']}/manifestar",
        {"tipo": "210210", "ambiente": "1"},
    ),
    "nfe_eventos_rtc.registrar_evento_rtc": (
        "POST",
        f"/v1/nfe/{CHAVES['nfe']}/eventos-rtc",
        {"tipo": "112110", "ind_quitacao": "1", "ambiente": "1"},
    ),
    "contingencia.transmitir": (
        "POST",
        f"/v1/contingencia/{CHAVES['nfce_offline']}/transmitir",
        {},
    ),
    "contingencia.enviar_epec": ("POST", f"/v1/contingencia/{CHAVES['nfe_epec']}/epec", {}),
    "transportes_transmissao.emitir_cte": (
        "POST",
        "/v1/transportes/cte/emitir",
        {**payload_cte(), "ambiente": "producao"},
    ),
    "transportes_transmissao.emitir_mdfe": (
        "POST",
        "/v1/transportes/mdfe/emitir",
        {**payload_mdfe(), "ambiente": "producao"},
    ),
    "transportes_ctesimp.emitir_cte_simplificado": (
        "POST",
        "/v1/transportes/cte-simplificado/emitir",
        ctesimp_comum.pedido(ambiente="producao", chave=_chave("57", 71), numero=71),
    ),
    "transportes_cteos.emitir_cteos": (
        "POST",
        "/v1/transportes/cte-os/emitir",
        cteos_comum.pedido(ambiente="producao"),
    ),
    "transportes_eventos.cancelar_cte": (
        "POST",
        f"/v1/transportes/cte/{CHAVES['cte']}/cancelar",
        {"justificativa": JUSTIFICATIVA},
    ),
    "transportes_eventos.carta_correcao_cte": (
        "POST",
        f"/v1/transportes/cte/{CHAVES['cte']}/carta-correcao",
        {"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "PRESTACAO DE SERVICO"}]},
    ),
    "transportes_cteos.cancelar_cteos": (
        "POST",
        f"/v1/transportes/cte-os/{CHAVES['cteos']}/cancelar",
        {"justificativa": JUSTIFICATIVA},
    ),
    "transportes_cteos.carta_correcao_cteos": (
        "POST",
        f"/v1/transportes/cte-os/{CHAVES['cteos']}/carta-correcao",
        {"correcoes": [{"grupo": "compl", "campo": "xObs", "valor": "OBSERVACAO"}]},
    ),
    "transportes_eventos_mdfe.cancelar_mdfe": (
        "POST",
        f"/v1/transportes/mdfe/{CHAVES['mdfe']}/cancelar",
        {"justificativa": JUSTIFICATIVA},
    ),
    "transportes_eventos_mdfe.encerrar_mdfe": (
        "POST",
        f"/v1/transportes/mdfe/{CHAVES['mdfe']}/encerrar",
        {"municipio_ibge": "5208707"},
    ),
    "transportes_eventos_mdfe.incluir_condutor_mdfe": (
        "POST",
        f"/v1/transportes/mdfe/{CHAVES['mdfe']}/condutores",
        {"nome": "CONDUTOR DE TESTE", "cpf": "11144477735"},
    ),
    "transportes_eventos_mdfe.incluir_dfe_mdfe": (
        "POST",
        f"/v1/transportes/mdfe/{CHAVES['mdfe']}/dfe",
        {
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
    "transportes_eventos.registro_multimodal_cte": (
        "POST",
        f"/v1/transportes/cte/{CHAVES['cte']}/registro-multimodal",
        {"registro": "TRANSBORDO NO PORTO DE SANTOS", "ambiente": "producao"},
    ),
    "transportes_eventos.comprovante_entrega_cte": (
        "POST",
        f"/v1/transportes/cte/{CHAVES['cte']}/comprovante-entrega",
        {**_ENTREGA, "ambiente": "producao"},
    ),
    "transportes_eventos.cancelar_comprovante_entrega_cte": (
        "POST",
        f"/v1/transportes/cte/{CHAVES['cte']}/comprovante-entrega/cancelar",
        {"protocolo_comprovante": "135260000000002", "ambiente": "producao"},
    ),
    "transportes_eventos.insucesso_entrega_cte": (
        "POST",
        f"/v1/transportes/cte/{CHAVES['cte']}/insucesso-entrega",
        {
            "data_hora_tentativa": "2020-01-02T10:00:00-03:00",
            "motivo": "1",
            "ambiente": "producao",
        },
    ),
    "transportes_eventos.cancelar_insucesso_entrega_cte": (
        "POST",
        f"/v1/transportes/cte/{CHAVES['cte']}/insucesso-entrega/cancelar",
        {"protocolo_insucesso": "135260000000002", "ambiente": "producao"},
    ),
    "transportes_tomador.desacordo_cte": (
        "POST",
        f"/v1/transportes/cte/{CHAVES['cte']}/desacordo",
        {"observacao": "MERCADORIA NAO FOI ENTREGUE", "ambiente": "producao"},
    ),
    "transportes_tomador.cancelar_desacordo_cte": (
        "POST",
        f"/v1/transportes/cte/{CHAVES['cte']}/desacordo/cancelar",
        {"protocolo_desacordo": "135260000000002", "ambiente": "producao"},
    ),
    "transportes_tomador.desacordo_cteos": (
        "POST",
        f"/v1/transportes/cte-os/{CHAVES['cteos']}/desacordo",
        {"observacao": "SERVICO NAO FOI PRESTADO", "ambiente": "producao"},
    ),
    "transportes_tomador.cancelar_desacordo_cteos": (
        "POST",
        f"/v1/transportes/cte-os/{CHAVES['cteos']}/desacordo/cancelar",
        {"protocolo_desacordo": "135260000000002", "ambiente": "producao"},
    ),
    "transportes_eventos_mdfe.pagamento_operacao_mdfe": (
        "POST",
        f"/v1/transportes/mdfe/{CHAVES['mdfe']}/pagamento-operacao",
        {"quantidade_viagens": 1, "numero_viagem": 1, "pagamentos": [_PAGAMENTO]},
    ),
    "transportes_eventos_mdfe.alteracao_pagamento_mdfe": (
        "POST",
        f"/v1/transportes/mdfe/{CHAVES['mdfe']}/alteracao-pagamento",
        {"pagamento": _PAGAMENTO},
    ),
    "transportes_eventos_mdfe.confirmacao_servico_mdfe": (
        "POST",
        f"/v1/transportes/mdfe/{CHAVES['mdfe']}/confirmacao-servico",
        {"ambiente": "producao"},
    ),
    **{
        rota: pedido
        for slug in ("nfcom", "nfag", "nfgas")
        for rota, pedido in (
            (
                f"{slug}.emitir_{slug}",
                ("POST", f"/v1/{slug}/emitir", {**_corpo_dfe(slug), "ambiente": "producao"}),
            ),
            (
                f"{slug}.cancelar_{slug}",
                ("POST", f"/v1/{slug}/{CHAVES[slug]}/cancelar", {"justificativa": JUSTIFICATIVA}),
            ),
            (
                f"{slug}.vincular_pagamento_{slug}",
                ("POST", f"/v1/{slug}/{CHAVES[slug]}/vincular-pagamento", {"pgto": _PGTO_DFE}),
            ),
        )
    },
}


PEDIDOS["nf3e.emitir_nf3e"] = ("POST", "/v1/nf3e/emitir", nf3e_comum.pedido(ambiente="producao"))
PEDIDOS["nf3e.cancelar_nf3e"] = (
    "POST",
    f"/v1/nf3e/{CHAVES['nf3e']}/cancelar",
    {"justificativa": JUSTIFICATIVA},
)


def test_toda_rota_travada_aqui_tem_pedido_de_producao() -> None:
    assert set(PEDIDOS) == {rota for rota, (_, prova) in TRAVADAS.items() if prova == AQUI}


PEDIDOS["dce.emitir_dce"] = (
    "POST",
    "/v1/dce/emitir",
    {
        "serie": 1,
        "ambiente": "producao",
        "emissor": dce_comum.emissor(),
        "documento": dce_comum.documento(),
    },
)
PEDIDOS["dce.cancelar_dce"] = (
    "POST",
    f"/v1/dce/{CHAVES['dce']}/cancelar",
    {"justificativa": JUSTIFICATIVA},
)


class _Espiao:
    """Transporte que só registra: a recusa tem de vir antes de qualquer chamada."""

    def __init__(self) -> None:
        self.chamadas: list[str] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas.append(url)
        return retorno_nfe("<cStat>999</cStat><xMotivo>sonda</xMotivo>")


#: CT-e e CT-e OS: o evento lê o CNPJ do emitente do XML assinado gravado (`infCte/emit/CNPJ`).
_XML_CTE = (
    '<CTe xmlns="http://www.portalfiscal.inf.br/cte"><infCte><ide><dhEmi>2020-01-01T00:00:00-03:00</dhEmi>'
    f"</ide><emit><CNPJ>{CNPJ}</CNPJ></emit></infCte></CTe>"
)


_NS_CTE = 'xmlns="http://www.portalfiscal.inf.br/cte"'
_XML_RECEBIDO_CTE = (
    f"<cteProc {_NS_CTE}><CTe><infCte><ide><toma3><toma>0</toma></toma3></ide>"
    f"<rem><CNPJ>{CNPJ}</CNPJ></rem></infCte></CTe></cteProc>"
)
_XML_RECEBIDO_CTEOS = f"<cteOSProc {_NS_CTE}><CTeOS><infCte><toma><CNPJ>{CNPJ}</CNPJ></toma></infCte></CTeOS></cteOSProc>"


def _documento(
    tenant_id: uuid.UUID, tipo: TipoDocumento, chave: str, *, protocolo: str | None = "1"
) -> FiscalDocument:
    xml = _XML_CTE if tipo in (TipoDocumento.CTE, TipoDocumento.CTE_OS) else "<NFe/>"
    return FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=tipo,
        ambiente=AmbienteFiscal.PRODUCAO,
        chave=chave,
        numero="1",
        serie="1",
        codigo_status="100" if protocolo else None,
        protocolo=protocolo and "135260000000001",
        xml_assinado=xml,
        xml_autorizado="<nfeProc/>" if protocolo else None,
    )


async def _contar(sessao) -> tuple[int, ...]:
    sessao.expire_all()
    return (
        await sessao.scalar(select(func.count()).select_from(FiscalDocument)),
        await sessao.scalar(select(func.count()).select_from(NfeEvento)),
        await sessao.scalar(select(func.count()).select_from(Invoice)),
        await sessao.scalar(select(func.count()).select_from(DocumentoContingencia)),
        await sessao.scalar(select(func.count()).select_from(EventoRecebido)),
        # Nem a intenção do cancelamento da NFC-e é gravada antes da trava.
        await sessao.scalar(select(func.count()).select_from(NfceCancelamento)),
    )


@pytest.fixture
async def tenant_de_producao(cliente, app_teste, sessao_db, monkeypatch):
    """Escopo completo (inclusive `producao`) e certificado ativo; nenhum modelo habilitado pelo operador."""
    import importlib
    import pkgutil

    import app.api.v1 as v1
    from app.certificates import service as certificados
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    sobrescritas_antes = dict(app_teste.dependency_overrides)
    espiao = _Espiao()
    for info in pkgutil.iter_modules(v1.__path__):
        modulo = importlib.import_module(f"{v1.__name__}.{info.name}")
        for nome in dir(modulo):
            if nome.startswith("obter_transporte"):
                app_teste.dependency_overrides[getattr(modulo, nome)] = lambda: espiao

    abertos: list[str] = []
    original = certificados.abrir_para_uso

    async def abrir(*args, **kwargs):
        abertos.append(kwargs.get("operacao", ""))
        return await original(*args, **kwargs)

    monkeypatch.setattr(certificados, "abrir_para_uso", abrir)

    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"prod-trava-{uuid.uuid4().hex[:8]}", "nome": "Emitente"}
    )
    assert criado.status_code == 201, criado.text
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": ESCOPOS_COMPLETOS},
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    cabecalho = {"X-API-Key": rotacao.json()["api_key"]}
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho,
    )
    assert enviado.status_code == 201, enviado.text

    tenant_id = uuid.UUID(criado.json()["id"])
    nfce = _documento(tenant_id, TipoDocumento.NFCE, CHAVES["nfce_offline"], protocolo=None)
    epec = _documento(tenant_id, TipoDocumento.NFE, CHAVES["nfe_epec"], protocolo=None)
    sessao_db.add_all(
        [
            _documento(tenant_id, TipoDocumento.NFE, CHAVES["nfe"]),
            _documento(tenant_id, TipoDocumento.NFCE, CHAVES["nfce"]),
            _documento(tenant_id, TipoDocumento.CTE, CHAVES["cte"]),
            _documento(tenant_id, TipoDocumento.CTE_OS, CHAVES["cteos"]),
            _documento(tenant_id, TipoDocumento.MDFE, CHAVES["mdfe"]),
            _documento(tenant_id, TipoDocumento.NFCOM, CHAVES["nfcom"]),
            _documento(tenant_id, TipoDocumento.NFAG, CHAVES["nfag"]),
            _documento(tenant_id, TipoDocumento.NFGAS, CHAVES["nfgas"]),
            _documento(tenant_id, TipoDocumento.NF3E, CHAVES["nf3e"]),
            _documento(tenant_id, TipoDocumento.DCE, CHAVES["dce"]),
            nfce,
            epec,
        ]
    )
    await sessao_db.flush()
    for documento, modelo, tp_emis in ((nfce, "65", "9"), (epec, "55", "4")):
        sessao_db.add(
            DocumentoContingencia(
                tenant_id=tenant_id,
                fiscal_document_id=documento.id,
                modelo=modelo,
                chave=documento.chave,
                tp_emis=tp_emis,
                uf="GO",
                ambiente="1",
                autorizador="normal",
                emitido_em=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
                status="pendente",
            )
        )
    # Documentos que o tenant recebeu pela distribuição DF-e (desacordo do tomador e confirmação do contratante).
    for chave, xml, modelo in (
        (CHAVES["cte"], _XML_RECEBIDO_CTE, "cte"),
        (CHAVES["cteos"], _XML_RECEBIDO_CTEOS, "cte"),
        (CHAVES["mdfe"], "<mdfeProc/>", "mdfe"),
    ):
        sessao_db.add(
            DocumentoRecebido(
                tenant_id=tenant_id,
                modelo=modelo,
                direcao="recebido",
                cnpj=CNPJ,
                ambiente="1",
                chave=chave,
                nsu=f"{int(chave[-9:]):015d}",
                tipo="completo",
                situacao="autorizada",
                protocolo="135260000000001",
                autorizado_em=datetime.now(UTC),
                xml_completo=xml,
            )
        )
    await sessao_db.commit()
    yield {"cabecalho": cabecalho, "espiao": espiao, "abertos": abertos}
    app_teste.dependency_overrides.clear()
    app_teste.dependency_overrides.update(sobrescritas_antes)
    registro_padrao.resetar()


@pytest.mark.parametrize("rota", sorted(PEDIDOS))
async def test_producao_sem_habilitacao_recusa_antes_de_tudo(
    rota, cliente, sessao_db, tenant_de_producao
) -> None:
    metodo, caminho, corpo = PEDIDOS[rota]
    antes = await _contar(sessao_db)
    resposta = await cliente.request(
        metodo,
        caminho,
        json=corpo,
        headers={**tenant_de_producao["cabecalho"], "Idempotency-Key": f"producao-{rota}"},
    )
    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO.value
    assert tenant_de_producao["espiao"].chamadas == []
    assert tenant_de_producao["abertos"] == []
    assert await _contar(sessao_db) == antes


async def test_habilitar_o_modelo_libera_a_trava(cliente, sessao_db, tenant_de_producao) -> None:
    """Contraprova: com o modelo habilitado, a mesma chamada passa da trava (e chega ao certificado)."""
    from app.db.models.tenant import Tenant

    tenant = (await sessao_db.scalars(select(Tenant).where(Tenant.slug.like("prod-trava-%")))).one()
    tenant.producao_modelos = ["mdfe"]
    await sessao_db.commit()
    metodo, caminho, corpo = PEDIDOS["transportes_eventos_mdfe.cancelar_mdfe"]
    resposta = await cliente.request(
        metodo, caminho, json=corpo, headers=tenant_de_producao["cabecalho"]
    )
    assert resposta.json().get("codigo") != CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO.value
    assert tenant_de_producao["abertos"] == ["assinatura"]


# ------------------------------------------------------------- repetição devolve o gravado, sem trava de produção
#: Rota → (método, caminho, corpo, como semear o que já existe). A produção do modelo está desligada: devolver o
#: resultado gravado não transmite nada, então a repetição não pode virar 403.
async def _semear_emissao(
    sessao, tenant_id, tipo: TipoDocumento, chave: str, idempotencia: str | None
):
    fatura = None
    if idempotencia is not None:
        fatura = Invoice(
            tenant_id=tenant_id,
            idempotency_key=idempotencia,
            tipo_documento=tipo,
            valor_servico="100.00",
            descricao_servico="Venda",
            competencia="2026-12",
            ambiente=AmbienteFiscal.PRODUCAO,
        )
        sessao.add(fatura)
        await sessao.flush()
    documento = _documento(tenant_id, tipo, chave)
    documento.invoice_id = fatura.id if fatura is not None else None
    sessao.add(documento)
    await sessao.commit()


async def _semear_cancelamento(sessao, tenant_id, chave: str):
    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id, FiscalDocument.chave == chave
        )
    )
    sessao.add(
        NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento="110111",
            sequencia=1,
            cstat="135",
            protocolo_evento="135260000000099",
            xml_evento="<evento/>",
        )
    )
    await sessao.commit()


REPETICOES = {
    "nfe_emissao.emitir_nfe": "nfe",
    "nfce.emitir_nfce": "nfce",
    "transportes_transmissao.emitir_cte": "cte",
    "transportes_transmissao.emitir_mdfe": "mdfe",
    "transportes_cteos.emitir_cteos": "cteos",
    "transportes_ctesimp.emitir_cte_simplificado": "cte",
    "transportes_eventos.cancelar_cte": "cancelamento",
    "transportes_cteos.cancelar_cteos": "cancelamento",
    "transportes_eventos_mdfe.cancelar_mdfe": "cancelamento",
    "contingencia.transmitir": "contingencia",
}


@pytest.mark.parametrize("rota", sorted(REPETICOES))
async def test_repeticao_devolve_o_gravado_com_a_producao_desligada(
    rota, cliente, sessao_db, tenant_de_producao
) -> None:
    from app.db.models.tenant import Tenant

    tenant = (await sessao_db.scalars(select(Tenant).where(Tenant.slug.like("prod-trava-%")))).one()
    metodo, caminho, corpo = PEDIDOS[rota]
    idempotencia = f"repeticao-{rota}"
    tipo = REPETICOES[rota]
    if tipo in ("nfe", "nfce"):
        documento = TipoDocumento.NFE if tipo == "nfe" else TipoDocumento.NFCE
        await _semear_emissao(
            sessao_db,
            tenant.id,
            documento,
            _chave("55" if tipo == "nfe" else "65", 70),
            idempotencia,
        )
    elif tipo in ("cte", "mdfe", "cteos"):
        documento = {"cte": TipoDocumento.CTE, "mdfe": TipoDocumento.MDFE}.get(
            tipo, TipoDocumento.CTE_OS
        )
        await _semear_emissao(sessao_db, tenant.id, documento, corpo["chave"], None)
    elif tipo == "cancelamento":
        await _semear_cancelamento(sessao_db, tenant.id, caminho.split("/")[-2])
    else:
        linha = await sessao_db.scalar(
            select(DocumentoContingencia).where(
                DocumentoContingencia.chave == CHAVES["nfce_offline"]
            )
        )
        documento = await sessao_db.get(FiscalDocument, linha.fiscal_document_id)
        documento.protocolo = "135260000000077"
        await sessao_db.commit()

    resposta = await cliente.request(
        metodo,
        caminho,
        json=corpo,
        headers={**tenant_de_producao["cabecalho"], "Idempotency-Key": idempotencia},
    )

    assert resposta.status_code in (200, 201), resposta.text
    dados = resposta.json()
    assert (
        dados.get("ja_existia")
        or dados.get("duplicado")
        or dados.get("autorizado")
        or dados.get("status") == "autorizada"
    ), dados
    assert tenant_de_producao["espiao"].chamadas == []
    assert tenant_de_producao["abertos"] == []


@pytest.mark.parametrize(
    ("valor", "status"), [("homologacao", None), ("producao", 403), ("1", 422), ("PRODUCAO", 422)]
)
async def test_inutilizacao_le_o_ambiente_pela_fonte_unica(
    valor, status, cliente, tenant_de_producao
) -> None:
    """Cada valor que o pedido aceita (`homologacao`, `producao`) e os que ele recusa. Homologação passa da trava
    (falta o endpoint da UF: 501); produção sem habilitação, 403; fora do domínio, 422."""
    _, caminho, corpo = PEDIDOS["nfe_inutilizacao.inutilizar_numeracao"]
    resposta = await cliente.post(
        caminho, json={**corpo, "ambiente": valor}, headers=tenant_de_producao["cabecalho"]
    )
    if status is None:
        assert resposta.json().get("codigo") != CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO.value
    else:
        assert resposta.status_code == status, resposta.text
