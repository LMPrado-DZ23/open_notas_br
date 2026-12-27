"""`_cents` e `_ppm` só como inteiro JSON em todo modelo do tipo comum, sem quebrar a repetição do pedido gravado.

O Pydantic lia `"100.00"` como 100 centavos: quem manda reais emitia cem vezes menos. Pela rota, com PostgreSQL real e
autorizador simulado (`/v2`) ou dublê (`/v1`):

- valor em texto, com casas ou booleano num pedido novo é 422 com o campo, sem gravar nem numerar, e a chave fica livre;
- o mesmo valor em texto na repetição de um pedido gravado devolve o documento gravado: a impressão guardada sempre foi a
  do valor convertido;
- chave nova com o documento já gravado: igual à NF-e nos dez modelos (ONB-020/021).
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from app.contrato_v2.repeticao import exigir_inteiros
from app.contrato_v2.tipos import Centavos, Estrito, InteiroDeTexto, Ppm, PpmMva, lendo_texto
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, Invoice
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy import func, select

from tests import bpe_comum, bpe_variantes, contrato_v2_comum, dce_comum, nf3e_comum, nfcom_comum
from tests.dfe_servicos_comum import DOCUMENTOS
from tests.test_bpe_variantes_rotas_v1 import _ret as ret_bpe

CALCULO = {
    "id": "6f8f5d6a-6f3c-4c53-9e0c-0d8a1a1f0001",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1",
}


@dataclass(frozen=True)
class Caso:
    slug: str
    corpo: Callable[[], dict[str, Any]]
    #: Resposta do autorizador ao corpo SOAP da emissão v1; `None`: a v1 do modelo não usa o tipo comum.
    recepcao: Callable[[bytes], bytes] | None = None


def _bpe() -> dict[str, Any]:
    return {
        "dhEmi": bpe_comum.MOMENTO.isoformat(),
        "emitente": bpe_comum.emitente(),
        "documento": bpe_comum.documento(),
    }


def _bpe_variante(var: str) -> Callable[[], dict[str, Any]]:
    def corpo() -> dict[str, Any]:
        base = bpe_variantes.pedido(var)
        return {
            "dhEmi": bpe_comum.MOMENTO.isoformat(),
            "emitente": base["emitente"],
            "documento": base["documento"],
        }

    return corpo


def _servicos(doc: Any) -> Caso:
    return Caso(
        doc.slug,
        lambda: {"emitente": doc.comum.emitente(), "documento": doc.comum.documento()},
        doc.autoriza,
    )


def _sem_envelope(corpo: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in corpo.items() if k not in ("referencia", "ambiente", "calculo")}


NFE = Caso("nfe", lambda: _sem_envelope(contrato_v2_comum.pedido()))
CASOS = [
    NFE,
    Caso("nfce", lambda: _sem_envelope(contrato_v2_comum.pedido_nfce())),
    *(_servicos(doc) for doc in DOCUMENTOS),
    Caso(
        "nf3e",
        nf3e_comum.pedido,
        lambda corpo: nf3e_comum.ret_nf3e(nf3e_comum.chave_enviada(corpo)),
    ),
    Caso("bpe", _bpe, ret_bpe),
    Caso("bpe-tm", _bpe_variante("tm"), ret_bpe),
    Caso("bpe-ta", _bpe_variante("ta"), ret_bpe),
    Caso(
        "dce",
        lambda: {"emissor": dce_comum.emissor(), "documento": dce_comum.documento()},
        lambda corpo: dce_comum.ret_dce(dce_comum.chave_do_envio(corpo)),
    ),
]
COM_V1 = [caso for caso in CASOS if caso.recepcao is not None]
TODOS = pytest.mark.parametrize("caso", CASOS, ids=[c.slug for c in CASOS])
V1 = pytest.mark.parametrize("caso", COM_V1, ids=[c.slug for c in COM_V1])
#: A NF3e não tem rota só de geração.
GERAM = pytest.mark.parametrize(
    "caso",
    [c for c in COM_V1 if c.slug != "nf3e"],
    ids=[c.slug for c in COM_V1 if c.slug != "nf3e"],
)
#: Formas que o tipo aceitava, e nenhuma é inteiro JSON.
FORMAS = {"texto": str, "texto-com-casas": lambda v: f"{v}.00", "numero-com-casas": float}


def em_texto(valor: Any, forma: Callable[[int], Any]) -> Any:
    """O corpo com cada `_cents` e `_ppm` na forma dada."""
    if isinstance(valor, dict):
        return {
            k: forma(v)
            if k.endswith(("_cents", "_ppm")) and isinstance(v, int)
            else em_texto(v, forma)
            for k, v in valor.items()
        }
    if isinstance(valor, list):
        return [em_texto(v, forma) for v in valor]
    return copy.deepcopy(valor)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await nfcom_comum.tenant_nfcom(cliente, sessao_db)
    for doc in DOCUMENTOS:
        await doc.comum.cadastrar_endpoints(sessao_db)
    await bpe_comum.cadastrar_endpoints(sessao_db)
    await bpe_variantes.cadastrar_endpoints_variantes(sessao_db)
    sessao_db.add_all(nf3e_comum.endpoints())
    await sessao_db.commit()
    return dados


def _v2(caso: Caso) -> dict[str, Any]:
    return {
        "referencia": uuid.uuid4().hex,
        "ambiente": "simulacao",
        "calculo": CALCULO,
        **caso.corpo(),
    }


async def _emitir_v2(cliente, tenant, caso: Caso, corpo: dict, chave: str | None = None):
    return await cliente.post(
        f"/v2/{caso.slug}/documentos",
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": chave or corpo["referencia"]},
    )


async def _emitir_v1(cliente, tenant, caso: Caso, corpo: dict, chave: str):
    return await cliente.post(
        f"/v1/{caso.slug}/emitir",
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": chave},
    )


async def _contagens(sessao_db) -> tuple[int, int, int]:
    sessao_db.expire_all()
    return tuple(  # type: ignore[return-value]
        [
            await sessao_db.scalar(select(func.count()).select_from(tabela))
            for tabela in (DocumentoV2, FiscalDocument, Invoice)
        ]
    )


def _recusados(resposta) -> list[list]:
    """Os campos recusados; todos `_cents` ou `_ppm`, com a mensagem do contrato."""
    assert resposta.status_code == 422, resposta.text
    erros = resposta.json()["detail"]
    assert {e["type"] for e in erros} == {"int_type"}
    assert all("inteiro JSON" in e["msg"] and e["loc"][0] == "body" for e in erros), erros
    assert all(e["loc"][-1].endswith(("_cents", "_ppm")) for e in erros), erros
    return [e["loc"] for e in erros]


def _quantos(corpo: Any) -> int:
    if isinstance(corpo, dict):
        return sum(
            1 if k.endswith(("_cents", "_ppm")) and isinstance(v, int) else _quantos(v)
            for k, v in corpo.items()
        )
    return sum(_quantos(v) for v in corpo) if isinstance(corpo, list) else 0


@pytest.mark.parametrize("forma", FORMAS.values(), ids=FORMAS)
@TODOS
async def test_onb_011_v2_valor_que_nao_e_inteiro_num_pedido_novo_e_422_sem_gastar_nada(
    cliente, tenant, sessao_db, caso, forma
) -> None:
    corpo = _v2(caso)

    recusado = await _emitir_v2(cliente, tenant, caso, em_texto(corpo, forma))

    assert len(_recusados(recusado)) == _quantos(corpo)
    assert await _contagens(sessao_db) == (0, 0, 0)
    corrigido = await _emitir_v2(cliente, tenant, caso, corpo)
    assert corrigido.status_code == 201, corrigido.text
    assert (corrigido.json()["estado"], corrigido.json()["numero"]) == ("autorizado", 1)


@pytest.mark.parametrize("forma", FORMAS.values(), ids=FORMAS)
@TODOS
async def test_onb_021_v2_repeticao_em_texto_de_pedido_gravado_devolve_o_gravado(
    cliente, tenant, sessao_db, caso, forma
) -> None:
    corpo = _v2(caso)
    primeira = await _emitir_v2(cliente, tenant, caso, corpo)
    assert primeira.status_code == 201, primeira.text
    antes = await _contagens(sessao_db)

    repetida = await _emitir_v2(cliente, tenant, caso, em_texto(corpo, forma))

    assert repetida.status_code == 200, repetida.text
    assert repetida.json() == {**primeira.json(), "ja_existia": True}
    # O valor continua na impressão: outro valor em texto é outro pedido.
    outro = await _emitir_v2(cliente, tenant, caso, em_texto(corpo, lambda v: forma(v + 1)))
    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert await _contagens(sessao_db) == antes


@V1
async def test_v1_texto_so_vale_para_repetir_o_gravado(
    cliente, tenant, sessao_db, transporte_falso, caso
) -> None:
    enviados: list[bytes] = []

    async def autorizador(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return caso.recepcao(corpo)

    transporte_falso["impl"] = autorizador
    corpo, chave = caso.corpo(), f"venda-{uuid.uuid4().hex}"
    texto = em_texto(corpo, FORMAS["texto-com-casas"])

    assert len(_recusados(await _emitir_v1(cliente, tenant, caso, texto, chave))) == _quantos(corpo)
    assert enviados == [] and await _contagens(sessao_db) == (0, 0, 0)

    primeira = await _emitir_v1(cliente, tenant, caso, corpo, chave)
    assert primeira.status_code in (200, 201) and int(primeira.json()["numero"]) == 1, primeira.text
    repetida = await _emitir_v1(cliente, tenant, caso, texto, chave)
    assert repetida.status_code == 200, repetida.text
    assert repetida.json()["chave"] == primeira.json()["chave"]
    assert len(enviados) == 1 and await _contagens(sessao_db) == (0, 1, 1)


@GERAM
async def test_v1_gerar_sem_chave_de_idempotencia_recusa_texto(
    cliente, tenant, sessao_db, caso
) -> None:
    """A geração sem transmissão não tem o que repetir: o texto é recusado no corpo."""
    resposta = await cliente.post(
        f"/v1/{caso.slug}", json=em_texto(caso.corpo(), str), headers=tenant["cabecalho"]
    )
    assert _recusados(resposta) and await _contagens(sessao_db) == (0, 0, 0)


@TODOS
async def test_onb_020_v2_chave_nova_com_o_documento_ja_gravado(
    cliente, tenant, sessao_db, caso
) -> None:
    """Igual à NF-e: a chave é a `referencia`. Chave nova com a referência gravada é recusada sem tocar no documento;
    referência nova com o mesmo conteúdo é outro pedido, com o número seguinte."""
    corpo = _v2(caso)
    primeira = (await _emitir_v2(cliente, tenant, caso, corpo)).json()
    antes = await _contagens(sessao_db)

    divergente = await _emitir_v2(cliente, tenant, caso, corpo, chave=uuid.uuid4().hex)

    assert divergente.status_code == 422, divergente.text
    assert divergente.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"
    assert await _contagens(sessao_db) == antes
    nova = await _emitir_v2(cliente, tenant, caso, {**corpo, "referencia": uuid.uuid4().hex})
    assert nova.status_code == 201, nova.text
    assert (nova.json()["ja_existia"], nova.json()["numero"]) == (False, primeira["numero"] + 1)
    assert nova.json()["chave"] != primeira["chave"]
    gravada = await _emitir_v2(cliente, tenant, caso, corpo)
    assert gravada.status_code == 200 and gravada.json()["chave"] == primeira["chave"]


@V1
async def test_v1_chave_nova_com_o_documento_ja_gravado_e_outro_pedido(
    cliente, tenant, sessao_db, transporte_falso, caso
) -> None:
    """Como `POST /v1/nfe/emitir`: quem diz que é o mesmo pedido é a chave, e o corpo igual com outra chave numera de
    novo. O documento gravado não muda."""

    async def autorizador(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return caso.recepcao(corpo)

    transporte_falso["impl"] = autorizador
    corpo = caso.corpo()
    primeira = await _emitir_v1(cliente, tenant, caso, corpo, "venda-0001")
    segunda = await _emitir_v1(cliente, tenant, caso, corpo, "venda-0002")

    assert [int(r.json()["numero"]) for r in (primeira, segunda)] == [1, 2], segunda.text
    assert await _contagens(sessao_db) == (0, 2, 2)
    repetida = await _emitir_v1(cliente, tenant, caso, corpo, "venda-0001")
    assert repetida.json()["chave"] == primeira.json()["chave"]


async def test_v1_chave_nova_na_nfe_e_a_referencia_dos_outros_modelos(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    from tests.nfe_comum import autorizar_enviado
    from tests.test_nfe_emitir_rota import _corpo

    transporte_falso["impl"] = autorizar_enviado
    numeros = []
    for chave in ("venda-0001", "venda-0002", "venda-0001"):
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=_corpo(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": chave},
        )
        numeros.append(resposta.json()["numero"])
    assert numeros == [1, 2, 1] and await _contagens(sessao_db) == (0, 2, 2)


class _Item(Estrito):
    v_cents: Centavos
    p_ppm: Ppm | None = None
    m_ppm: PpmMva = 0


class _Grupo(Estrito):
    itens: list[_Item]
    solto: _Item | None = None


@pytest.mark.parametrize("valor", ["1", "1.00", 1.0, True, "abc", [1]])
@pytest.mark.parametrize("campo", ["v_cents", "p_ppm", "m_ppm"])
def test_fora_da_leitura_do_gravado_so_inteiro(campo, valor) -> None:
    with pytest.raises(ValidationError) as erro:
        _Item.model_validate({"v_cents": 1, campo: valor})
    assert [(e["type"], e["loc"]) for e in erro.value.errors()] == [("int_type", (campo,))]


@pytest.mark.parametrize("valor", [-1, 10**15 + 1])
def test_a_faixa_continua(valor) -> None:
    for leitura in (lendo_texto, lambda: lendo_texto(InteiroDeTexto)):
        with leitura(), pytest.raises(ValidationError):
            _Item(v_cents=valor)
        with leitura(), pytest.raises(ValidationError):
            _Item(v_cents=str(valor))  # type: ignore[arg-type]


def test_leitura_do_gravado_marca_so_o_que_nao_e_inteiro_e_acaba_com_o_bloco() -> None:
    bruto = {"itens": [{"v_cents": 5}, {"v_cents": "7.00", "p_ppm": 3}], "solto": {"v_cents": "9"}}
    with lendo_texto(InteiroDeTexto):
        with lendo_texto():
            assert type(_Item.model_validate({"v_cents": "7"}).v_cents) is int
        grupo = _Grupo.model_validate(bruto)
    assert grupo.model_dump(mode="json")["itens"][1]["v_cents"] == 7
    with pytest.raises(RequestValidationError) as erro:
        exigir_inteiros(grupo)
    assert [e["loc"] for e in erro.value.errors()] == [
        ("body", "itens", 1, "v_cents"),
        ("body", "solto", "v_cents"),
    ]
    exigir_inteiros(_Grupo.model_validate({"itens": [{"v_cents": 7}]}))
    with pytest.raises(ValidationError):
        _Grupo.model_validate(bruto)
