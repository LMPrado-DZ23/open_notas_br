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

Consultas que não gravam efeito fiscal (situação, status, recibo, distribuição DF-e, reconciliação) seguem a regra
que a NFS-e já tinha: não passam pela habilitação do modelo. Consultar não emite, não cancela nem queima número; a
consulta de produção continua exigindo o escopo de emissão onde já exigia (`ambiente_da_consulta`).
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
from app.core.transmissao import MODELOS_HABILITAVEIS, modelo_do_codigo
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from sqlalchemy import func, select

from notasbr.chave import montar_chave
from tests import cteos_comum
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
PROVA_V2 = "tests/test_contrato_v2_credenciais.py (_exigir_producao: habilitação, escopo e 409 até ONB-106)"

#: Rota (`módulo.função`) que transmite com efeito fiscal → (modelo, prova).
TRAVADAS: dict[str, tuple[str, str]] = {
    "nfe_emissao.emitir_nfe": ("nfe", AQUI),
    "nfce.emitir_nfce": ("nfce", AQUI),
    "nfce.gerar_nfce_assinada": ("nfce", AQUI),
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
    "transportes_eventos.cancelar_cte": ("cte", AQUI),
    "transportes_eventos.carta_correcao_cte": ("cte", AQUI),
    "transportes_cteos.cancelar_cteos": ("cteos", AQUI),
    "transportes_cteos.carta_correcao_cteos": ("cteos", AQUI),
    "transportes_eventos_mdfe.cancelar_mdfe": ("mdfe", AQUI),
    "transportes_eventos_mdfe.encerrar_mdfe": ("mdfe", AQUI),
    "transportes_eventos_mdfe.incluir_condutor_mdfe": ("mdfe", AQUI),
    "transportes_eventos_mdfe.incluir_dfe_mdfe": ("mdfe", AQUI),
    # NFS-e: a trava está no serviço (`servico.emitir`, `cancelamento`, `eventos`).
    "emissoes.emitir": ("nfse-nacional/nfse-municipal", PROVA_NFSE),
    "emissoes.cancelar_emissao": ("nfse-nacional/nfse-municipal", PROVA_NFSE),
    "emissoes.registrar_evento": ("nfse-nacional", PROVA_NFSE),
    # Lote e integrações gravam a fatura sem `ambiente` (homologação) e emitem por `servico.emitir`, que tem a
    # trava: se um dia aceitarem produção, a recusa já está no caminho (`test_o_lote_chega_ao_servico_com_a_trava`).
    "lotes.criar_lote": ("nfse-nacional/nfse-municipal", "servico.emitir"),
    "integracoes.dz23_venda": ("nfse-nacional/nfse-municipal", "servico.emitir"),
    "integracoes.brizu_atendimento": ("nfse-nacional/nfse-municipal", "servico.emitir"),
    # Contrato v2: `_exigir_ambiente` → `_exigir_producao` (habilitação, escopo e 409 até a homologação real).
    "documentos.emitir_documento": ("v2", PROVA_V2),
    "operacoes.inutilizar_faixa": ("v2", PROVA_V2),
    "recebidos.manifestar": ("v2", PROVA_V2),
    "vendas.registrar_venda": ("v2", "documentos.emitir_documento / emissoes.emitir_nfse"),
    "vendas.confirmar_pagamento": ("v2", "documentos.emitir_documento / emissoes.emitir_nfse"),
    # Evento v2 age sobre documento v2 gravado; documento v2 de produção não nasce enquanto `_exigir_producao`
    # responde 409 (ONB-106).
    "documentos.pedir_evento": ("v2", "documento v2 de produção não existe (ONB-106)"),
}

#: Rota que fala com o autorizador, mas sem efeito fiscal → motivo.
SEM_EFEITO_FISCAL: dict[str, str] = {
    "nfe_emissao.status_nfe": "status do serviço: consulta",
    "nfe_consulta.situacao_nfe": "situação da NF-e: consulta (produção exige escopo de emissão)",
    "nfe_consulta.reconciliar_nfe": "consulta a chave e grava o veredito local; não emite nem cancela",
    "nfce.situacao_nfce": "situação da NFC-e: consulta",
    "nfce.reconciliar_nfce": "consulta a chave e grava o veredito local",
    "nfe_recibo.consultar_recibo": "recibo do lote: consulta",
    "nfe_dfe.consultar_dfe": "distribuição DF-e: leitura do que já existe no AN",
    "transportes_consulta.consultar_por_chave": "situação de CT-e/MDF-e: consulta",
    "transportes_status.consultar_status_transporte": "status do serviço: consulta",
    "transportes_mdfe_nao_encerrados.consultar_nao_encerrados": "consulta de MDF-e não encerrados",
    "transportes_mdfe_dfe.consultar_distribuicao": "distribuição DF-e do MDF-e: leitura",
    "emissoes.reconciliar_emissao": "NFS-e: consulta pelo id da DPS (a régua de origem desta decisão)",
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
    "documentos.reconsultar_documento": "consulta a situação do documento v2 gravado",
    "documentos.reconsultar_evento": "consulta a situação do evento v2 gravado",
    "operacoes.status_servico": "status do serviço: consulta",
    "recebidos.sincronizar": "distribuição DF-e: leitura",
}

#: Rotas travadas que o detector não vê (geram documento de produção sem falar com o autorizador).
FORA_DO_DETECTOR = {"nfce.gerar_nfce_assinada"}

#: Tarefas do worker (`WorkerSettings.functions` e `cron_jobs`) → o que fazem com o autorizador.
TAREFAS: dict[str, str] = {
    "ping": "sem autorizador",
    "heartbeat": "sem autorizador",
    "entregar_webhooks": "sem autorizador",
    "avisar_certificados_vencendo": "sem autorizador",
    "reconciliar_emissao_pendentes": "consulta da NFS-e pendente (sem efeito fiscal)",
    "processar_lote": "transmite: `lote_service.processar` → `servico.emitir` (trava; hoje só homologação)",
}

_MODULOS_QUE_MONTAM_TRANSPORTE = ("app.nfse.adapter", "app.nfse.factory")


def _nome(funcao) -> str:
    return f"{funcao.__module__.rsplit('.', 1)[-1]}.{funcao.__name__}"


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


# --------------------------------------------------------------------------------------------- slugs e admin
def test_slugs_sao_os_do_modelo_v2_e_os_do_admin() -> None:
    from app.contrato_v2.modelos import ModeloV2

    assert set(MODELOS_HABILITAVEIS) <= {str(modelo) for modelo in ModeloV2}
    (literal,) = typing.get_args(admin.ProducaoIn.model_fields["modelos"].annotation)
    assert set(typing.get_args(literal)) == set(MODELOS_HABILITAVEIS)


@pytest.mark.parametrize(
    ("codigo", "slug"),
    [("55", "nfe"), ("65", "nfce"), ("57", "cte"), ("67", "cteos"), ("58", "mdfe"), ("99", "99")],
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
    "nfe": _chave("55", 1),
    "cte": _chave("57", 2),
    "cteos": _chave("67", 3),
    "mdfe": _chave("58", 4),
    "nfce_offline": _chave("65", 5, "9"),
    "nfe_epec": _chave("55", 6, "4"),
}

_NFCE = {
    **PEDIDO,
    "modelo": "65",
    "url_qrcode": "https://nfce.example.invalid/qrcode",
    "url_consulta": "https://nfce.example.invalid/consulta",
    "ambiente": "1",
}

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
}


def test_toda_rota_travada_aqui_tem_pedido_de_producao() -> None:
    assert set(PEDIDOS) == {rota for rota, (_, prova) in TRAVADAS.items() if prova == AQUI}


class _Espiao:
    """Transporte que só registra: a recusa tem de vir antes de qualquer chamada."""

    def __init__(self) -> None:
        self.chamadas: list[str] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas.append(url)
        return retorno_nfe("<cStat>999</cStat><xMotivo>sonda</xMotivo>")


def _documento(
    tenant_id: uuid.UUID, tipo: TipoDocumento, chave: str, *, protocolo: str | None = "1"
) -> FiscalDocument:
    return FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=tipo,
        ambiente=AmbienteFiscal.PRODUCAO,
        chave=chave,
        numero="1",
        serie="1",
        codigo_status="100" if protocolo else None,
        protocolo=protocolo and "135260000000001",
        xml_assinado="<NFe/>",
        xml_autorizado="<nfeProc/>" if protocolo else None,
    )


async def _contar(sessao) -> tuple[int, int, int, int]:
    sessao.expire_all()
    return (
        await sessao.scalar(select(func.count()).select_from(FiscalDocument)),
        await sessao.scalar(select(func.count()).select_from(NfeEvento)),
        await sessao.scalar(select(func.count()).select_from(Invoice)),
        await sessao.scalar(select(func.count()).select_from(DocumentoContingencia)),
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
            _documento(tenant_id, TipoDocumento.CTE, CHAVES["cte"]),
            _documento(tenant_id, TipoDocumento.CTE_OS, CHAVES["cteos"]),
            _documento(tenant_id, TipoDocumento.MDFE, CHAVES["mdfe"]),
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
    await sessao_db.commit()
    yield {"cabecalho": cabecalho, "espiao": espiao, "abertos": abertos}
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
