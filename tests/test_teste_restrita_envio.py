"""Roteiro da pessoa dona, modo envio: o fluxo inteiro na SEFIN falsa, com queda e recusa em cada etapa."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import ClassVar

import httpx
import pytest
from app.certificates import revogacao
from app.certificates.cofre import CertificadoA1
from app.core.config import Settings, get_settings
from app.core.fiscal import hoje_em_brasilia
from app.db.models.contrato_v2 import EventoV2
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import TenantCertificate, TenantFiscalConfig
from app.db.session import dispose_engine, obter_sessionmaker
from app.nfse import adapter as modulo_adapter
from app.nfse.dps import id_dps
from app.nfse.leiaute import versao_do_xml
from lxml import etree
from scripts.teste_restrita import __main__ as roteiro
from scripts.teste_restrita import banco_local, envio, motor_local, rede_fechada, trava
from scripts.teste_restrita import relatorio as relatorios
from scripts.teste_restrita.conversa import Parada
from scripts.teste_restrita.envio import Andamento, Envio
from scripts.teste_restrita.relatorio import Relatorio
from sqlalchemy import select, update

from tests.apoio_emissao_municipal import QuedaDoProcesso, derrubada
from tests.icp_sintetica import PADRAO as ICP_SINTETICA
from tests.test_fase2_certificado import CNPJ, SENHA, gerar_pfx
from tests.test_nfse_homologacao_102 import RAIZ, Restrita, _circuitos_limpos, _erro
from tests.test_nfse_rede_livre import _vencer
from tests.test_teste_restrita_ensaio import BASE, confiar_na_icp_de_teste, responder

__all__ = ["_circuitos_limpos"]

ETAPAS = ["Emissão", "Consulta", "XML e PDF", "Substituição", "Cancelamento"]


@pytest.fixture
def sefin(monkeypatch, app_teste, cliente_real_com_rede_trocada) -> Restrita:
    servidor = Restrita()
    monkeypatch.setattr(
        modulo_adapter,
        "criar_cliente",
        lambda *_a, **_k: httpx.Client(transport=httpx.MockTransport(servidor)),
    )
    app_teste.dependency_overrides[get_settings] = _conf
    yield servidor
    app_teste.dependency_overrides.clear()


def _conf() -> Settings:
    return Settings(environment="test", nfse_adapter="sefin")


@pytest.fixture
def andamento(tmp_path) -> Andamento:
    return Andamento(
        arquivo=tmp_path / "andamento.json",
        cnpj=CNPJ,
        competencia=hoje_em_brasilia().isoformat(),
        respostas=BASE.como_dict(),
    )


@pytest.fixture
def rodar(cliente, sefin, tmp_path):
    """Uma execução do roteiro, lendo o andamento do disco como faria depois de uma queda."""
    pfx = gerar_pfx()
    certificado = CertificadoA1.de_pfx(pfx, SENHA.decode())
    vezes = iter(range(99))

    async def _rodar(andamento: Andamento) -> Relatorio:
        relido = Andamento.ler(andamento.arquivo) or andamento
        relatorio = Relatorio("envio", "sha")
        pasta = tmp_path / f"execucao-{next(vezes)}"
        pasta.mkdir()
        sessoes = obter_sessionmaker()
        try:
            chave = await envio.preparar(sessoes, relido, pfx, SENHA.decode())
            consultar = motor_local.consulta_na_sefin(certificado, _conf())
            assinada = envio.dps_assinada(sessoes)
            await Envio(cliente, chave, relido, relatorio, pasta, consultar, assinada).executar()
        finally:
            await envio.apagar_certificados(sessoes)
        relatorio.pasta = pasta  # type: ignore[attr-defined]
        return relatorio

    return _rodar


@pytest.fixture(autouse=True)
def _relatorio_com_pasta(monkeypatch):
    """`Relatorio` tem `slots`; aqui ele leva junto a pasta da execução."""
    monkeypatch.setitem(globals(), "Relatorio", type("RelatorioDoTeste", (Relatorio,), {}))


def _notas(sefin: Restrita) -> int:
    return len(sefin.duble._emitidas)


async def _certificados() -> int:
    async with obter_sessionmaker()() as sessao:
        return len((await sessao.scalars(select(TenantCertificate))).all())


@pytest.mark.parametrize("regime", ["1", "2", "3"])
async def test_fluxo_inteiro_em_homologacao_no_102(rodar, sefin, andamento, regime: str) -> None:
    andamento.respostas["regime"] = regime
    relatorio = await rodar(andamento)

    assert [(e.nome, e.resultado) for e in relatorio.etapas] == [(n, "PASSOU") for n in ETAPAS]
    assert {e.leiaute for e in relatorio.etapas if e.nome != "XML e PDF"} == {"1.02"}
    assert relatorio.etapas[0].codigo == "cStat 100"
    assert all(url.startswith(f"{RAIZ}/") for _, url in sefin.pedidos)
    assert len(sefin.dps) == 2 and len(sefin.eventos) == 1
    for xml in (*sefin.dps, *sefin.eventos):
        assert versao_do_xml(xml).value == "1.02"
        assert [no.text for no in etree.fromstring(xml).iter("{*}tpAmb")] == ["2"]
    primeira, segunda = (etree.fromstring(xml) for xml in sefin.dps)
    for tag in ("vServ", "cTribNac", "cLocPrestacao", "dCompet"):
        assert primeira.findtext(f".//{{*}}{tag}") == segunda.findtext(f".//{{*}}{tag}")
    assert segunda.findtext(".//{*}subst/{*}cMotivo") == "99"

    gravados = {p.name for p in relatorio.pasta.iterdir()}
    assert gravados == {
        "nota.xml",
        "nota.pdf",
        "nota-substituta.xml",
        "nota-substituta.pdf",
        "cancelamento.xml",
    }
    publico = relatorio.gravar(relatorio.pasta).read_text(encoding="utf-8")
    publico += (relatorio.pasta / "relatorio.json").read_text(encoding="utf-8")
    for proibido in (CNPJ, *sefin.duble._emitidas, "Empresa Teste", SENHA.decode(), "<NFSe"):
        assert proibido not in publico
    assert await _certificados() == 0


async def test_rodar_de_novo_depois_do_fim_nao_envia_nada(rodar, sefin, andamento) -> None:
    await rodar(andamento)
    envios = len([1 for metodo, _ in sefin.pedidos if metodo == "POST"])
    relatorio = await rodar(andamento)
    assert len([1 for metodo, _ in sefin.pedidos if metodo == "POST"]) == envios == 3
    detalhes = {etapa.nome: etapa.detalhe for etapa in relatorio.etapas}
    assert "este roteiro já a tinha substituído" in detalhes["Emissão"]
    assert "este roteiro já a tinha cancelado" in detalhes["Substituição"]
    assert await _certificados() == 0


def _armar(sefin: Restrita, etapa: str, queda: BaseException, *, processa: bool) -> None:
    """A queda acontece na etapa: depois de a SEFIN processar o pedido, ou sem ela o processar."""
    emitir, evento = sefin._emitir, sefin._evento

    def na_emissao(dps: bytes) -> httpx.Response:
        if (b"<subst>" in dps) is (etapa == "Substituição"):
            sefin.processa, sefin.depois = processa, queda
        return emitir(dps)

    def no_evento(chave: str, pedido: bytes) -> httpx.Response:
        sefin.eventos.append(pedido)
        if processa:
            sefin.duble.registrar_evento(chave, pedido)
        raise queda

    if etapa == "Cancelamento":
        sefin._evento = no_evento  # type: ignore[method-assign]
    else:
        sefin._emitir = na_emissao  # type: ignore[method-assign]

    def consertar() -> None:
        sefin._emitir, sefin._evento = emitir, evento  # type: ignore[method-assign]
        sefin.processa, sefin.depois = True, None

    sefin.consertar = consertar  # type: ignore[attr-defined]


@pytest.mark.parametrize("processa", [True, False], ids=["processou", "nao-processou"])
@pytest.mark.parametrize("tipo", ["processo-morto", "sem-resposta"])
@pytest.mark.parametrize("etapa", ["Emissão", "Substituição", "Cancelamento"])
async def test_queda_em_cada_etapa_continua_sem_duplicar(
    rodar, sefin, andamento, etapa: str, tipo: str, processa: bool
) -> None:
    andamento.gravar()
    if tipo == "processo-morto":
        _armar(sefin, etapa, QuedaDoProcesso(), processa=processa)
        await derrubada(rodar(andamento))
    else:
        _armar(sefin, etapa, httpx.ReadTimeout("sem resposta"), processa=processa)
        sefin.da_consulta = httpx.Response(503, json={})
        sefin.do_evento = httpx.Response(503, json={})
        with pytest.raises(Parada) as parada:
            await rodar(andamento)
        assert parada.value.codigo == "SEM_DESFECHO"
        sefin.da_consulta = sefin.do_evento = None
    sefin.consertar()
    assert await _certificados() == 0

    # Com a dúvida ainda dentro da reserva de dez minutos, nada vai de novo.
    antes = (len(sefin.dps), len(sefin.eventos))
    if not processa:
        with pytest.raises(Parada) as parada:
            await rodar(andamento)
        assert parada.value.codigo == "SEM_DESFECHO"
        assert (len(sefin.dps), len(sefin.eventos)) == antes
    await _vencer()
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(EventoV2).values(created_at=EventoV2.created_at - timedelta(minutes=11))
        )
        await sessao.commit()
    try:
        relatorio = await rodar(andamento)
    except Parada as parada:
        # A SEFIN negou a nota: a execução seguinte usa referência nova.
        assert not processa, parada
        relatorio = await rodar(andamento)

    assert [e.nome for e in relatorio.etapas] == ETAPAS
    assert _notas(sefin) == 2
    if processa:
        assert len(sefin.dps) == 2 and len(sefin.eventos) == 1


@pytest.mark.parametrize("etapa", ["Emissão", "Substituição", "Cancelamento"])
async def test_recusa_em_cada_etapa_para_com_o_codigo_da_sefin(
    rodar, sefin, andamento, etapa: str
) -> None:
    andamento.gravar()
    recusa = _erro("E0312", "O servico nao e administrado pelo municipio")
    emitir, evento = sefin._emitir, sefin._evento
    if etapa == "Cancelamento":
        sefin._evento = lambda _chave, _pedido: recusa  # type: ignore[method-assign]
    else:
        sefin._emitir = lambda dps: (  # type: ignore[method-assign]
            recusa if (b"<subst>" in dps) is (etapa == "Substituição") else emitir(dps)
        )
    with pytest.raises(Parada) as parada:
        await rodar(andamento)
    assert parada.value.codigo == "E0312"
    assert etapa in str(parada.value)
    assert await _certificados() == 0
    antes = _notas(sefin)
    assert antes == ETAPAS[2:].index(etapa) if etapa != "Emissão" else antes == 0

    sefin._emitir, sefin._evento = emitir, evento  # type: ignore[method-assign]
    assert [e.nome for e in (await rodar(andamento)).etapas] == ETAPAS
    assert _notas(sefin) == 2


async def test_andamento_ilegivel_nao_recomeca(andamento) -> None:
    andamento.arquivo.write_text("{", encoding="utf-8")
    with pytest.raises(Parada, match="não apague"):
        Andamento.ler(andamento.arquivo)


async def test_a_configuracao_gravada_e_sempre_homologacao(rodar, andamento) -> None:
    await rodar(andamento)
    async with obter_sessionmaker()() as sessao:
        (config,) = (await sessao.scalars(select(TenantFiscalConfig))).all()
    assert config.ambiente.value == "homologacao"
    assert 40_000 <= int(config.serie_dps) <= 49_999


def _envio(andamento: Andamento, pasta, identificador: str = "") -> Envio:
    async def assinada(_referencia: str) -> str:
        return identificador

    relatorio = Relatorio("envio", "")
    return Envio(None, "", andamento, relatorio, pasta, lambda _chave: b"", assinada)


NOTA = (
    '<NFSe versao="{nota}"><infNFSe Id="NFS{chave}"><cStat>100</cStat>'
    '<DPS versao="{dps}"><infDPS Id="{id_dps}"><tpAmb>{ambiente}</tpAmb></infDPS></DPS></infNFSe></NFSe>'
)


@pytest.mark.parametrize(
    ("trocado", "codigo"),
    [
        ({}, ""),
        ({"ambiente": "1"}, "AMBIENTE"),
        ({"nota": "1.01"}, "LEIAUTE"),
        ({"dps": "1.01"}, "LEIAUTE"),
        ({"chave": "2"}, "NOTA_TROCADA"),
        ({"id_dps": "outra"}, "NOTA_TROCADA"),
    ],
)
async def test_nota_autorizada_em_producao_ou_noutro_leiaute_para(
    andamento, tmp_path, trocado: dict[str, str], codigo: str
) -> None:
    """Direto na conferência: o motor já recusa essas notas antes, e o roteiro não depende disso."""

    esperado = id_dps(BASE.municipio, CNPJ, andamento.serie, 1)
    campos = {"nota": "1.02", "dps": "1.02", "ambiente": "2", "chave": "1", "id_dps": esperado}

    async def arquivo(_caminho: str) -> bytes:
        return NOTA.format(**{**campos, **trocado}).encode()

    conduzir = _envio(andamento, tmp_path, esperado)
    api = SimpleNamespace(arquivo=arquivo)
    if not codigo:
        assert await conduzir._baixar(api, {"chave": "1"}, "r", "nota")
        return
    with pytest.raises(Parada) as parada:
        await conduzir._baixar(api, {"chave": "1"}, "r", "nota")
    assert parada.value.codigo == codigo
    assert list(tmp_path.iterdir()) == [], "nota que não é a do teste não fica na pasta"


async def test_consulta_que_devolve_outra_nota_para(rodar, sefin, andamento, monkeypatch) -> None:
    outra = NOTA.format(nota="1.02", dps="1.02", ambiente="2", chave="1", id_dps="x").encode()
    monkeypatch.setattr(motor_local, "consulta_na_sefin", lambda *_a: lambda _chave: outra)
    with pytest.raises(Parada) as parada:
        await rodar(andamento)
    assert parada.value.codigo == "NOTA_TROCADA"
    assert len(sefin.dps) == 1


async def test_dps_assinada_de_outra_empresa_ou_serie_para(andamento, tmp_path) -> None:
    """A DPS do banco também é conferida: cidade, CNPJ e série são os deste teste."""
    alheia = id_dps(BASE.municipio, CNPJ, 1, 1)
    xml = NOTA.format(nota="1.02", dps="1.02", ambiente="2", chave="1", id_dps=alheia).encode()
    with pytest.raises(Parada) as parada:
        await _envio(andamento, tmp_path, alheia)._conferir_identidade(xml, {"chave": "1"}, "r")
    assert parada.value.codigo == "NOTA_TROCADA"


@pytest.mark.parametrize(
    ("etapa", "estado", "existia", "operacao", "aceita"),
    [
        ("emissao", "autorizado", False, None, True),
        ("emissao", "autorizado", True, None, True),
        ("emissao", "cancelado", False, None, False),
        ("emissao", "cancelado", True, None, False),
        ("emissao", "cancelado", True, "rejeitado", False),
        ("emissao", "cancelado", True, "autorizado", True),
        ("emissao", "cancelado", True, "cancelado", True),
        ("emissao", "cancelamento_pendente", True, "autorizado", False),
        ("substituicao", "cancelado", True, None, False),
        ("substituicao", "cancelado", True, "situacao_incerta", False),
        ("substituicao", "cancelado", True, "registrado", True),
        ("substituicao", "cancelado", False, "registrado", False),
        ("substituicao", "cancelamento_pendente", True, "situacao_incerta", True),
        ("substituicao", "cancelamento_pendente", True, None, False),
        ("emissao", "denegado", False, None, False),
        ("substituicao", "estado_novo", True, "registrado", False),
    ],
)
async def test_so_estado_previsto_segue_adiante(
    andamento, tmp_path, etapa: str, estado: str, existia: bool, operacao: str | None, aceita: bool
) -> None:
    referencia = getattr(andamento, etapa)
    nota = {"estado": estado, "chave": "1"}
    respostas: dict[str, object] = {f"/{referencia}": nota if existia else None}
    if etapa == "emissao":
        respostas[f"/{andamento.substituicao}"] = operacao and {"estado": operacao}
    else:
        de_outro = {"idempotencia": "de-outro", "estado": "registrado"}
        proprio = {"idempotencia": andamento.cancelamento, "estado": operacao}
        respostas[f"/{referencia}/eventos"] = [de_outro, *([proprio] if operacao else [])]

    async def ler(caminho: str) -> object:
        return respostas[caminho]

    async def pedir(*_args: object, **_campos: object) -> object:
        assert not existia, "nota que já existe não pode ser pedida de novo"
        return nota

    conduzir = _envio(andamento, tmp_path)
    chamada = conduzir._nota(
        SimpleNamespace(ler=ler, pedir=pedir), "Nota", etapa, "", {"referencia": referencia}
    )
    if aceita:
        assert (await chamada)["estado"] == estado
        return
    with pytest.raises(Parada) as parada:
        await chamada
    assert parada.value.codigo == "ESTADO"
    assert getattr(andamento, etapa) == referencia


async def test_fim_da_primeira_sem_prova_e_perguntado_pela_substituta(
    rodar, andamento, monkeypatch
) -> None:
    """A SEFIN aceitou a substituta e a antiga ainda aparece ativa: a reconsulta da substituta traz a prova."""
    ler, pedir, perguntadas = envio._Api.ler, envio._Api.pedir, []

    async def ler_sem_prova(self: envio._Api, caminho: str) -> dict[str, object] | None:
        nota = await ler(self, caminho)
        if nota is not None and caminho == f"/{andamento.emissao}" and not perguntadas:
            nota["estado"] = "autorizado"
        return nota

    async def anotar(self: envio._Api, caminho: str, *args: object, **campos: object) -> object:
        if caminho.endswith("/reconsultar"):
            perguntadas.append(caminho)
        return await pedir(self, caminho, *args, **campos)

    monkeypatch.setattr(envio._Api, "ler", ler_sem_prova)
    monkeypatch.setattr(envio._Api, "pedir", anotar)
    assert [e.nome for e in (await rodar(andamento)).etapas] == ETAPAS
    assert perguntadas == [f"/{andamento.substituicao}/reconsultar"]


@pytest.mark.parametrize(
    ("etapa", "frase"), [("emissao", "fim da primeira"), ("substituicao", "não aparece cancelada")]
)
async def test_nota_que_nao_aparece_cancelada_nao_passa(
    rodar, andamento, monkeypatch, etapa: str, frase: str
) -> None:
    ler = envio._Api.ler

    async def sem_cancelar(self: envio._Api, caminho: str) -> dict[str, object] | None:
        nota = await ler(self, caminho)
        if nota is not None and caminho == f"/{getattr(andamento, etapa)}":
            nota["estado"] = "autorizado"
        return nota

    monkeypatch.setattr(envio._Api, "ler", sem_cancelar)
    andamento.gravar()
    with pytest.raises(Parada, match=frase):
        await rodar(andamento)


# ------------------------------------------------------------------------------------------- produção e banco


@pytest.mark.parametrize("host", ["sefin.nfse.gov.br", "adn.nfse.gov.br", "www.nfse.gov.br"])
def test_host_de_producao_nao_resolve_durante_o_envio(host: str) -> None:
    import _socket

    with rede_fechada.sem_producao(), pytest.raises(rede_fechada.RedeFechada):
        _socket.getaddrinfo(host, 443)


def test_trava_de_producao_deixa_passar_a_homologacao_e_o_banco() -> None:
    with rede_fechada.sem_producao():
        for argumentos in (("sefin.producaorestrita.nfse.gov.br", 443), ("127.0.0.1", 5432)):
            rede_fechada._gancho("socket.getaddrinfo", argumentos)


class DockerFalso:
    """Guarda o que existe e de quem é: `None` não existe, `True` tem o rótulo do roteiro, `False` é de outro."""

    def __init__(
        self, *, conteiner: bool | None = None, volume: bool | None = None, recusa: str = ""
    ) -> None:
        self.comandos: list[tuple[str, ...]] = []
        self.entradas: list[str] = []
        self.ambientes: list[str] = []
        self.donos = {"container": conteiner, "volume": volume}
        self._recusa = recusa

    def __call__(self, *argumentos: str, entrada: str = "", ambiente=None):
        self.comandos.append(argumentos)
        self.entradas.append(entrada)
        self.ambientes.extend((ambiente or {}).values())
        saida, erro, falhou = "", "", argumentos[0] == self._recusa
        if argumentos[1] == "inspect":
            dono = self.donos[argumentos[0]]
            erro = "daemon is busy" if falhou else f"Error: No such {argumentos[0]}: x"
            falhou = falhou or dono is None
            saida = f"{banco_local.VALOR_DO_ROTULO}\n" if dono else "\n"
        elif argumentos[0] == "port":
            saida = "127.0.0.1:54321\n"
        return subprocess.CompletedProcess(argumentos, int(falhou), saida, erro)

    @property
    def mudancas(self) -> list[tuple[str, ...]]:
        return [c for c in self.comandos if c[0] != "info" and c[1] != "inspect"]


@pytest.mark.parametrize("existe", [True, False])
def test_banco_local_so_no_endereco_local_e_sem_senha_no_comando(existe: bool) -> None:
    docker = DockerFalso(conteiner=existe or None, volume=existe or None)
    banco = banco_local.BancoLocal(docker, lambda _s: None)
    url = banco.ligar()
    assert url.endswith("@127.0.0.1:54321/postgres")
    senha = url.partition("postgres:")[2].partition("@")[0]
    linha = " ".join(" ".join(comando) for comando in docker.comandos)
    assert senha not in linha and senha in "".join(docker.entradas)
    # `docker inspect` mostra o ambiente do contêiner: a senha que está lá não é a que vale.
    assert senha not in "".join(docker.ambientes)
    assert ("127.0.0.1::5432" in linha) is not existe
    rotulo = ("--label", f"{banco_local.ROTULO}={banco_local.VALOR_DO_ROTULO}")
    criados = [c for c in docker.comandos if c[0] == "run" or c[:2] == ("volume", "create")]
    assert len(criados) == (0 if existe else 2)
    assert all(" ".join(rotulo) in " ".join(comando) for comando in criados)

    docker.donos = {"container": True, "volume": True}
    banco.desligar(apagar=False)
    assert docker.mudancas[-1] == ("stop", banco_local.NOME)
    banco.desligar(apagar=True)
    assert docker.mudancas[-2:] == [
        ("rm", "-f", banco_local.NOME),
        ("volume", "rm", banco_local.NOME),
    ]


@pytest.mark.parametrize(
    ("conteiner", "volume"), [(False, None), (False, True), (None, False), (True, False)]
)
@pytest.mark.parametrize("acao", ["conferir", "ligar", "parar", "apagar"])
def test_conteiner_ou_volume_sem_o_rotulo_nao_e_tocado(
    conteiner: bool | None, volume: bool | None, acao: str
) -> None:
    docker = DockerFalso(conteiner=conteiner, volume=volume)
    banco = banco_local.BancoLocal(docker, lambda _s: None)
    acoes = {
        "conferir": banco.conferir,
        "ligar": banco.ligar,
        "parar": lambda: banco.desligar(apagar=False),
        "apagar": lambda: banco.desligar(apagar=True),
    }
    with pytest.raises(Parada, match="não foi criado por este roteiro") as parada:
        acoes[acao]()
    assert parada.value.codigo == "DOCKER_ALHEIO"
    assert docker.mudancas == []


@pytest.mark.parametrize("tipo", ["container", "volume"])
def test_docker_que_nao_responde_de_quem_e_nao_vale_como_inexistente(tipo: str) -> None:
    """`volume create` num nome já usado responde sucesso: supor que não existe seria usar o dos outros."""
    docker = DockerFalso(recusa=tipo)
    with pytest.raises(Parada) as parada:
        banco_local.BancoLocal(docker, lambda _s: None).ligar()
    assert parada.value.codigo == "DOCKER"
    banco_local.BancoLocal(docker).desligar(apagar=True)
    assert docker.mudancas == []


def test_desligar_sem_nada_criado_nao_faz_nada() -> None:
    docker = DockerFalso()
    banco_local.BancoLocal(docker).desligar(apagar=True)
    assert docker.mudancas == []


def test_sem_docker_explica_o_que_falta() -> None:
    def ausente(*_argumentos: str, **_campos: object):
        raise FileNotFoundError

    for docker in (ausente, DockerFalso(recusa="info")):
        with pytest.raises(Parada, match="Docker Desktop"):
            banco_local.BancoLocal(docker).conferir()
    banco_local.BancoLocal(DockerFalso()).conferir()
    with pytest.raises(Parada, match="recusou"):
        banco_local.BancoLocal(DockerFalso(recusa="run")).ligar()
    with pytest.raises(Parada, match="não ficou pronto"):
        banco_local.BancoLocal(DockerFalso(recusa="exec"), lambda _s: None).ligar()


def test_o_docker_nao_recebe_os_segredos_do_processo(monkeypatch) -> None:
    visto: dict[str, str] = {}
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "segredo")
    monkeypatch.setattr(
        banco_local.subprocess,
        "run",
        lambda *_a, env, **_k: visto.update(env) or SimpleNamespace(returncode=0),
    )
    banco_local._docker("info", ambiente={"X": "1"})
    assert visto["X"] == "1"
    assert not {"MASTER_ENCRYPTION_KEY", "DATABASE_URL"} & set(visto)


# ------------------------------------------------------------------------------------------- configuração


def test_configuracao_de_producao_no_ambiente_e_no_env_nao_chega_ao_motor(
    monkeypatch, tmp_path
) -> None:
    (tmp_path / ".env").write_text(
        "ENVIRONMENT=production\nSEFIN_PERMITIR_HOST_NAO_OFICIAL=true\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SEFIN_BASE_URL", "https://sefin.nfse.gov.br/v2")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.exemplo:8080")
    antes = dict(os.environ)
    chaves = set()
    for _ in range(2):
        with motor_local.configurado("postgresql+asyncpg://x@127.0.0.1/x") as conf:
            assert conf is get_settings()
            assert (conf.environment, conf.sefin_base_url) == ("development", "")
            assert not conf.sefin_permitir_host_nao_oficial
            assert conf.certificado_raizes_sinteticas_pem == ""
            assert "HTTPS_PROXY" not in os.environ
            chaves.add(conf.master_key())
    assert len(chaves) == 2
    assert dict(os.environ) == antes
    assert Settings.model_config["env_file"] == ".env"


@pytest.mark.parametrize(
    "campos",
    [
        {"environment": "production"},
        {"sefin_base_url": "https://sefin.nfse.gov.br/v2"},
        {"sefin_base_url": "http://sefin.producaorestrita.nfse.gov.br/SefinNacional"},
        {"sefin_base_url": "https://sefin.producaorestrita.nfse.gov.br.exemplo.com/x"},
        {"sefin_permitir_host_nao_oficial": True},
    ],
)
def test_destino_que_nao_e_a_producao_restrita_para(campos: dict[str, object]) -> None:
    with pytest.raises(Parada, match="Produção Restrita"):
        motor_local.conferir(Settings(_env_file=None, **{"environment": "development", **campos}))


def test_ambiente_trocado_no_codigo_para_antes_de_enviar(monkeypatch) -> None:
    monkeypatch.setattr(motor_local, "AMBIENTE", AmbienteFiscal.PRODUCAO)
    with (
        pytest.raises(Parada, match="Produção Restrita"),
        motor_local.configurado("postgresql+asyncpg://x@127.0.0.1/x"),
    ):
        pass


def test_andamento_com_ambiente_no_arquivo_e_recusado(andamento) -> None:
    andamento.gravar()
    bruto = json.loads(andamento.arquivo.read_text(encoding="utf-8"))
    andamento.arquivo.write_text(json.dumps({**bruto, "ambiente": "producao"}), encoding="utf-8")
    with pytest.raises(Parada, match="ilegível"):
        Andamento.ler(andamento.arquivo)


async def test_banco_apagado_no_meio_nao_emite_outra_nota(rodar, sefin, andamento) -> None:
    andamento.tenant_id = "00000000-0000-0000-0000-000000000001"
    andamento.gravar()
    with pytest.raises(Parada, match="foi apagado"):
        await rodar(andamento)
    assert sefin.pedidos == []


def test_consulta_recusada_explica_com_o_codigo(sefin) -> None:
    sefin._nota = lambda _chave: _erro("E2401", "chave nao encontrada")  # type: ignore[method-assign]
    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    with pytest.raises(Parada) as parada:
        motor_local.consulta_na_sefin(certificado, _conf())("3" * 50)
    assert parada.value.codigo == "E2401"


# ------------------------------------------------------------------------------------------- comando inteiro


class BancoFalso:
    """O banco da suíte no lugar do contêiner."""

    url = ""
    passos: ClassVar[list[str]] = []

    def conferir(self) -> None:
        self.passos.append("conferir")

    def ligar(self) -> str:
        self.passos.append("ligar")
        return self.url

    def desligar(self, *, apagar: bool) -> None:
        self.passos.append("apagar" if apagar else "parar")


@pytest.fixture
def comando(monkeypatch, tmp_path, sefin, banco_limpo):
    """`main(["--enviar"])` com as respostas dadas; só o Docker, a raiz da ICP e a SEFIN são de mentira."""
    monkeypatch.setattr(relatorios, "PASTA", tmp_path / "local")
    monkeypatch.setattr(trava, "ARQUIVO", tmp_path / "teste.lock")
    confiar_na_icp_de_teste(monkeypatch)
    (tmp_path / "local").mkdir()
    BASE.gravar(tmp_path / "local" / "respostas.json")
    pfx = tmp_path / "a1.pfx"
    pfx.write_bytes(gerar_pfx())
    BancoFalso.url, BancoFalso.passos = banco_limpo, []
    monkeypatch.setattr(roteiro, "BancoLocal", BancoFalso)
    de_verdade = motor_local.configurado

    @contextmanager
    def com_raiz_sintetica(url: str) -> Iterator[Settings]:
        with de_verdade(url):
            os.environ["CERTIFICADO_RAIZES_SINTETICAS_PEM"] = ICP_SINTETICA.raiz_pem
            get_settings.cache_clear()
            yield get_settings()

    monkeypatch.setattr(motor_local, "configurado", com_raiz_sintetica)

    async def _comando(*respostas: str) -> tuple[int, dict[str, dict[str, str]]]:
        antes = set((tmp_path / "local").iterdir())
        responder(monkeypatch, "2", str(pfx), *respostas)
        codigo = await asyncio.to_thread(roteiro.main, ["--enviar"])
        (pasta,) = [p for p in set((tmp_path / "local").iterdir()) - antes if p.is_dir()]
        lido = json.loads((pasta / "relatorio.json").read_text(encoding="utf-8"))
        return codigo, {etapa["nome"]: etapa for etapa in lido["etapas"]}

    return _comando


async def test_comando_inteiro_envia_e_apaga_tudo_no_fim(comando, sefin, capsys, caplog) -> None:
    caplog.set_level("DEBUG")
    travada: list[bool] = []
    sefin.no_envio = lambda: travada.append(rede_fechada._trava.sem_producao)
    codigo, etapas = await comando("S", "ENVIAR")
    assert travada == [True] and not rede_fechada._trava.sem_producao
    assert (codigo, list(etapas)) == (
        0,
        ["Conferência antes do envio", "Revogação do certificado", *ETAPAS],
    )
    assert etapas["Revogação do certificado"]["resultado"] == "NÃO CONFERIDA"
    assert BancoFalso.passos == ["conferir", "ligar", "apagar"]
    assert not (relatorios.PASTA / "andamento.json").exists()
    assert await _certificados() == 0
    visto = capsys.readouterr()
    assert "PRODUÇÃO RESTRITA" in visto.out and "Guarujá/SP" in visto.out and "10,00" in visto.out
    for proibido in (CNPJ, *sefin.duble._emitidas, "Empresa Teste", SENHA.decode()):
        assert proibido not in visto.out + visto.err + caplog.text


@pytest.mark.parametrize("palavra", ["", "S", "enviar", "sim"])
async def test_sem_a_palavra_nada_sai(comando, sefin, palavra: str) -> None:
    codigo, etapas = await comando("S", palavra, "")
    assert codigo == 1
    assert etapas["Parou aqui"]["codigo"] in ("NAO_CONFIRMADO", "CANCELADO")
    assert sefin.pedidos == [] and "ligar" not in BancoFalso.passos


async def test_comando_retomado_termina_sem_repetir_a_nota(comando, sefin, capsys) -> None:
    original, sefin._evento = sefin._evento, lambda *_a: _erro("E0840", "fora do prazo")
    codigo, etapas = await comando("S", "ENVIAR")
    assert (codigo, etapas["Parou aqui"]["codigo"]) == (1, "E0840")
    assert BancoFalso.passos[-1] == "parar"
    assert await _certificados() == 0
    await dispose_engine()

    sefin._evento = original
    codigo, etapas = await comando("ENVIAR")
    assert codigo == 0
    assert "continuou de uma execução anterior" in etapas["Emissão"]["detalhe"]
    assert "continua de onde parou" in capsys.readouterr().out
    assert _notas(sefin) == len(sefin.dps) == 2


async def test_andamento_de_outra_empresa_para(comando, andamento, sefin) -> None:
    andamento.arquivo, andamento.cnpj = relatorios.PASTA / "andamento.json", "99888777000161"
    andamento.gravar()
    codigo, etapas = await comando("ENVIAR")
    assert (codigo, etapas["Parou aqui"]["codigo"]) == (1, "CNPJ")
    assert sefin.pedidos == []


async def test_certificado_revogado_para_antes_da_primeira_nota(
    comando, sefin, monkeypatch
) -> None:
    async def revogada(*_args: object, **_campos: object) -> revogacao.Resultado:
        ate = datetime.now(UTC) + timedelta(hours=1)
        return revogacao.Resultado(revogacao.SituacaoRevogacao.REVOGADA, "na_lcr", ate)

    monkeypatch.setattr(revogacao, "consultar_cadeia", revogada)
    codigo, etapas = await comando("S", "ENVIAR")
    assert (codigo, etapas["Parou aqui"]["codigo"]) == (1, "CERTIFICADO")
    assert sefin.pedidos == [] and await _certificados() == 0


# ------------------------------------------------------------------------------------------- uma execução por vez


SEGURAR = """
import sys
from pathlib import Path
from scripts.teste_restrita import trava
trava.ARQUIVO = Path(sys.argv[1])
with trava.execucao_unica():
    print("aberta", flush=True)
    sys.stdin.read()
"""


async def test_segunda_janela_para_antes_de_perguntar_e_a_queda_solta_a_trava(
    comando, sefin
) -> None:
    """A outra janela é outro processo, derrubado sem despedida: o arquivo fica e não pode travar a próxima execução."""
    outra = subprocess.Popen(
        [sys.executable, "-c", SEGURAR, str(trava.ARQUIVO)],
        cwd=relatorios.RAIZ,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert outra.stdout is not None and outra.stdout.readline().strip() == "aberta"
        codigo, etapas = await comando("S", "ENVIAR")
        assert (codigo, list(etapas)) == (1, ["Parou aqui"])
        assert etapas["Parou aqui"]["codigo"] == "JA_ABERTO"
        assert BancoFalso.passos == [] and sefin.pedidos == []
    finally:
        outra.kill()
        outra.communicate()

    assert trava.ARQUIVO.exists()
    assert (await comando("S", "ENVIAR"))[0] == 0
    assert _notas(sefin) == 2


async def test_pasta_apagada_com_nota_no_banco_para_antes_de_emitir(comando, sefin) -> None:
    original, sefin._evento = sefin._evento, lambda *_a: _erro("E0840", "fora do prazo")
    assert (await comando("S", "ENVIAR"))[0] == 1
    await dispose_engine()
    sefin._evento = original
    (relatorios.PASTA / "andamento.json").unlink()

    for _ in range(2):
        antes = len(sefin.pedidos)
        codigo, etapas = await comando("S", "ENVIAR")
        assert (codigo, etapas["Parou aqui"]["codigo"]) == (1, "SEM_ANDAMENTO")
        assert "Recomeçar do zero" in etapas["Parou aqui"]["detalhe"]
        assert len(sefin.pedidos) == antes and _notas(sefin) == 2
        assert BancoFalso.passos[-1] == "parar"
        assert await _certificados() == 0
        await dispose_engine()


@pytest.mark.parametrize("processa", [True, False], ids=["processou", "nao-processou"])
async def test_pasta_apagada_com_nota_sem_desfecho_para_antes_de_emitir(
    comando, sefin, processa: bool
) -> None:
    """O motor não sabe se a nota existe: sem o andamento, ela conta como existente."""
    _armar(sefin, "Emissão", httpx.ReadTimeout("sem resposta"), processa=processa)
    sefin.da_consulta = httpx.Response(503, json={})
    codigo, etapas = await comando("S", "ENVIAR")
    assert (codigo, etapas["Parou aqui"]["codigo"]) == (1, "SEM_DESFECHO")
    await dispose_engine()
    sefin.da_consulta = None
    sefin.consertar()
    (relatorios.PASTA / "andamento.json").unlink()

    antes = len(sefin.pedidos)
    codigo, etapas = await comando("S", "ENVIAR")
    assert (codigo, etapas["Parou aqui"]["codigo"]) == (1, "SEM_ANDAMENTO")
    assert len(sefin.pedidos) == antes
    assert BancoFalso.passos[-1] == "parar"


async def test_banco_que_sobrou_de_um_teste_terminado_nao_impede_outro(
    rodar, sefin, andamento
) -> None:
    """Terminou, e o Docker não apagou o banco: as duas notas estão canceladas, nada fica pendente."""
    await rodar(andamento)
    andamento.arquivo.unlink()
    novo = Andamento(andamento.arquivo, CNPJ, andamento.competencia, BASE.como_dict())
    assert [e.nome for e in (await rodar(novo)).etapas] == ETAPAS
    assert _notas(sefin) == 4


async def test_a_conferencia_antes_do_envio_roda_com_a_rede_fechada(
    comando, sefin, monkeypatch
) -> None:
    fechada: list[bool] = []
    ensaiar = roteiro.ensaiar

    def vigiado(*args: object) -> None:
        fechada.append(rede_fechada._trava.fechada)
        ensaiar(*args)

    monkeypatch.setattr(roteiro, "ensaiar", vigiado)
    await comando("S", "")
    assert fechada == [True]
    assert sefin.pedidos == []


@pytest.mark.parametrize("comecado", [True, False])
async def test_interrompido_no_meio_avisa_que_a_nota_pode_existir(
    comando, andamento, monkeypatch, comecado: bool
) -> None:
    def interromper(*_args: object) -> None:
        if comecado:
            andamento.arquivo = relatorios.PASTA / "andamento.json"
            andamento.gravar()
        raise KeyboardInterrupt

    monkeypatch.setattr(roteiro, "_transmitir", interromper)
    _, etapas = await comando("S", "ENVIAR")
    assert ("pode ter sido emitida" in etapas["Roteiro"]["detalhe"]) is comecado
