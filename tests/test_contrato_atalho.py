"""O contrato dos atalhos de parceiro, situação por situação, congelado em `contrato_atalho.json`.

Cada linha cruza o que já existe do evento com o pedido (ou a falha) que chega, e guarda `status`, `codigo`, `motivo`,
os campos da resposta e a marca de "pode ter sido processada". Mudou uma linha, o teste reprova: mudança nessa rota só
entra declarada no CHANGELOG e avisada ao parceiro, e então a tabela é regravada com `GRAVAR_CONTRATO_ATALHO=1`.
"""

# ruff: noqa: F811 - as fixtures importadas voltam como nome de argumento
from __future__ import annotations

import json
import os
import pathlib
import uuid
from datetime import timedelta
from typing import Any

import pytest
from app.certificates.cofre import ErroCertificado
from app.certificates.service import CertificadoAmbiguo, ErroDeCertificadoDeTenant
from app.core.circuit import CircuitoAberto
from app.core.crypto import ErroDeCriptografia
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice
from app.db.models.tenant import TenantCertificate
from app.nfse import servico, tentativa
from app.nfse.abrasf204.roteamento import CodigoRotaMunicipal, ErroRotaMunicipal
from app.nfse.errors import ErroSefin, TipoErroFiscal
from sqlalchemy import delete, select, update
from sqlalchemy.exc import OperationalError

from tests.test_emissoes_ramos import cabecalho
from tests.test_nfse_substituicao_nacional import sefin, tenant  # noqa: F401 - fixtures

TABELA = pathlib.Path(__file__).with_name("contrato_atalho.json")
ROTAS = {
    "brizu": ("/v1/integracoes/brizu/atendimentos", "servico"),
    "dz23": ("/v1/integracoes/dz23/vendas", "descricao"),
}

#: O que já existe do evento quando o pedido chega.
ESTADOS = (
    "novo",
    "em_duvida_na_reserva_e_o_autorizador_tem_a_nota",
    "em_duvida_na_reserva_e_o_autorizador_nao_tem",
    "em_duvida_com_a_reserva_vencida",
    "autorizada",
    "cancelada",
    "recusada",
    "antigo_autorizado_que_pedia_producao",
    "antigo_recusado_que_pedia_producao",
)

#: O que muda no corpo em relação ao primeiro envio. `DESCRICAO` vira o nome do campo do parceiro.
PEDIDOS: dict[str, dict[str, Any]] = {
    "mesmo_conteudo": {},
    "outro_valor": {"valor": 41.0},
    "outra_descricao": {"DESCRICAO": "Outro"},
    "valor_zero": {"valor": 0},
    "valor_true": {"valor": True},
    "documento_numerico": {"cliente": {"documento": 11144477735}},
    "ambiente_invalido": {"ambiente": "outro"},
    "ambiente_producao": {"ambiente": "producao"},
    "campo_reservado": {"dps": {}},
}

#: Falhas no meio do pedido, com o mesmo conteúdo do primeiro envio.
FALHAS: dict[str, Any] = {
    "certificado_vencido": lambda: ErroCertificado("vencido", codigo="CERTIFICADO_VENCIDO"),
    "certificado_ambiguo": lambda: CertificadoAmbiguo("dois A1"),
    "cofre": lambda: ErroDeCertificadoDeTenant("cofre"),
    "cadastro": lambda: servico.ConfiguracaoFiscalAusente("sem cadastro"),
    "recusa_local": lambda: servico.ErroDeEmissao("recusa local"),
    "municipio_sem_registro": lambda: ErroRotaMunicipal(
        CodigoRotaMunicipal.MUNICIPIO_SEM_REGISTRO, "sem registro", pendencia="registrar"
    ),
    "autorizador_em_circuito_aberto": lambda: CircuitoAberto(30.0),
    "credencial_ilegivel": lambda: ErroDeCriptografia("chave trocada"),
    "banco_fora_depois_de_ler_a_fatura": lambda: OperationalError(
        "SELECT 1", {}, Exception("caiu")
    ),
    "erro_interno": lambda: RuntimeError("bug"),
}


def _corpo(parceiro: str, evento_id: str, mudanca: dict[str, Any] | None = None) -> dict[str, Any]:
    descricao = ROTAS[parceiro][1]
    corpo = {"evento_id": evento_id, "valor": 40.0, descricao: "Corte"}
    for chave, valor in (mudanca or {}).items():
        corpo[descricao if chave == "DESCRICAO" else chave] = valor
    return corpo


async def _enviar(cliente, empresa, parceiro: str, corpo: dict[str, Any]) -> dict[str, Any]:
    try:
        resposta = await cliente.post(ROTAS[parceiro][0], json=corpo, headers=cabecalho(empresa))
    except Exception:  # o cliente de teste relança o que o app responderia com 500
        return {"status": 500}  # sem nota, a falha sobe como sempre: o 500 genérico do app
    dados = resposta.json()
    linha: dict[str, Any] = {"status": resposta.status_code, "campos": sorted(dados)}
    for campo in ("codigo", "motivo", "pode_ter_sido_processada", "ja_existia", "ambiente"):
        if campo in dados:
            linha[campo] = dados[campo]
    return linha


async def _preparar(cliente, empresa, sefin, sessao_db, parceiro: str, estado: str, evento: str):
    """Deixa o evento no `estado`, pelo caminho que o produz."""
    if estado == "novo":
        return
    original = sefin.emitir

    def cair(dps: bytes):
        if estado.endswith("tem_a_nota"):
            original(dps)
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu")

    def recusar(_dps: bytes):
        raise ErroSefin(TipoErroFiscal.REJEICAO, "rejeitada")

    with pytest.MonkeyPatch.context() as troca:
        if estado.startswith("em_duvida"):
            troca.setattr(sefin, "emitir", cair)
        elif "recusad" in estado:
            troca.setattr(sefin, "emitir", recusar)
        await _enviar(cliente, empresa, parceiro, _corpo(parceiro, evento))
    fatura = (
        await sessao_db.execute(
            select(Invoice).where(Invoice.idempotency_key == f"{parceiro}:{evento}")
        )
    ).scalar_one()
    if estado == "cancelada":
        await sessao_db.execute(
            update(Invoice).where(Invoice.id == fatura.id).values(status=StatusFatura.CANCELADA)
        )
    if estado.startswith("antigo"):
        fatura.payload = {**fatura.payload, "ambiente": "producao"}
    await sessao_db.commit()


def _situacoes(estado: str) -> dict[str, tuple[dict[str, Any], Any]]:
    pedidos = {nome: (mudanca, None) for nome, mudanca in PEDIDOS.items()}
    if estado.startswith("antigo"):
        # O cliente antigo repete o corpo dele, que já trazia `producao`.
        pedidos = {
            nome: ({"ambiente": "producao", **mudanca}, None)
            for nome, (mudanca, _) in pedidos.items()
        }
    pedidos.update({nome: ({}, falha) for nome, falha in FALHAS.items()})
    pedidos["sem_certificado"] = ({}, None)
    return pedidos


@pytest.mark.parametrize("parceiro", sorted(ROTAS))
async def test_contrato_do_atalho_so_muda_declarado(
    cliente, tenant, sessao_db, sefin, monkeypatch, parceiro
) -> None:
    monkeypatch.setattr("app.nfse.factory.SefinMockAdapter", lambda *_a, **_k: sefin)
    casos = [
        (estado, nome, mudanca, falha, f"ev-{i}-{j}")
        for i, estado in enumerate(ESTADOS)
        for j, (nome, (mudanca, falha)) in enumerate(_situacoes(estado).items())
    ]
    for estado, _nome, _mudanca, _falha, evento in casos:
        await _preparar(cliente, tenant, sefin, sessao_db, parceiro, estado, evento)
    # Os casos sem certificado vão por último: apagado o A1, não dá para preparar mais nada.
    casos.sort(key=lambda caso: caso[1] == "sem_certificado")

    obtido: dict[str, dict[str, Any]] = {estado: {} for estado in ESTADOS}
    for estado, nome, mudanca, falha, evento in casos:
        if nome == "sem_certificado":
            await sessao_db.execute(
                delete(TenantCertificate).where(
                    TenantCertificate.tenant_id == uuid.UUID(tenant["id"])
                )
            )
            await sessao_db.commit()
        with pytest.MonkeyPatch.context() as troca:
            reserva = timedelta(0) if estado.endswith("vencida") else timedelta(days=1)
            troca.setattr(tentativa, "RESERVA", reserva)
            if falha is not None:

                async def levantar(*_a: Any, _falha=falha, **_k: Any) -> Any:
                    raise _falha()

                # Dentro da reserva o que roda é a consulta; fora dela, a emissão.
                troca.setattr(servico, "emitir", levantar)
                troca.setattr(servico, "reconciliar_emissao", levantar)
            obtido[estado][nome] = await _enviar(
                cliente, tenant, parceiro, _corpo(parceiro, evento, mudanca)
            )
    if "novo" in obtido:
        obtido["novo"]["evento_id_longo"] = await _enviar(
            cliente, tenant, parceiro, _corpo(parceiro, "x" * 300)
        )

    if os.environ.get("GRAVAR_CONTRATO_ATALHO"):
        TABELA.write_text(
            json.dumps(obtido, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    congelado = json.loads(TABELA.read_text(encoding="utf-8"))
    mudou = [
        f"{estado} / {nome}: era {congelado.get(estado, {}).get(nome)}, agora {linha}"
        for estado, linhas in obtido.items()
        for nome, linha in linhas.items()
        if congelado.get(estado, {}).get(nome) != linha
    ]
    assert not mudou, (
        "a rota do parceiro mudou sem declaração. Avise no CHANGELOG e ao parceiro e regrave com "
        "GRAVAR_CONTRATO_ATALHO=1:\n" + "\n".join(mudou)
    )
    assert {e: set(v) for e, v in congelado.items()} == {e: set(v) for e, v in obtido.items()}
