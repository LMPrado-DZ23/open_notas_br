"""Roteiro da pessoa dona, modo ensaio: o caminho inteiro com certificado sintético, sem rede e sem vazar dado."""

from __future__ import annotations

import _socket
import builtins
import json
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.config import Settings
from app.db.models.enums import AmbienteFiscal
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    NoEncryption,
    PrivateFormat,
    pkcs12,
)
from cryptography.x509.oid import NameOID
from lxml import etree
from pypdf import PdfReader
from scripts.teste_restrita import __main__ as roteiro
from scripts.teste_restrita import certificado as certificados
from scripts.teste_restrita import conversa, dados, ensaio, rede_fechada, relatorio
from scripts.teste_restrita import repositorio_windows as windows
from scripts.teste_restrita.conversa import Parada
from scripts.teste_restrita.dados import Respostas, Tomador

from tests.icp_sintetica import PADRAO
from tests.test_fase2_certificado import CNPJ, SENHA, gerar_pfx

NOME = "Empresa Teste LTDA"
CPF = "11144477735"
AC_ALHEIA = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AC que nao existe")])
CLIENTE = Tomador(
    CPF, "Ana Silva Cliente", "3509502", "13010000", "Rua das Flores", "77", "Centro Velho"
)
BASE = Respostas(
    municipio="3518701",  # Guarujá: usa o emissor nacional
    regime="3",
    inscricao_municipal="",
    c_trib_nac="010701",
    c_nbs="101011100",
    c_ind_op="030101",  # local do prestador: não exige cliente
    c_class_trib="000001",
    valor="10.00",
    tomador=None,
)


CONFIGURACAO = roteiro.configuracao_do_motor


def confiar_na_icp_de_teste(monkeypatch) -> None:
    """O roteiro ignora as variáveis do computador, e a raiz sintética da suíte vem por uma delas."""
    monkeypatch.setattr(
        roteiro,
        "configuracao_do_motor",
        lambda: CONFIGURACAO().model_copy(
            update={"certificado_raizes_sinteticas_pem": PADRAO.raiz_pem}
        ),
    )


@pytest.fixture(autouse=True)
def _pasta_local(tmp_path, monkeypatch):
    confiar_na_icp_de_teste(monkeypatch)
    monkeypatch.setattr(relatorio, "PASTA", tmp_path / "local")
    (tmp_path / "local").mkdir()


@pytest.fixture
def pfx(tmp_path) -> Path:
    arquivo = tmp_path / "meu certificado.pfx"
    arquivo.write_bytes(gerar_pfx())
    return arquivo


def responder(monkeypatch, *respostas: str, senha: str = SENHA.decode()) -> list[str]:
    """Roteiro de respostas, na ordem em que as perguntas aparecem. Devolve as perguntas feitas."""
    fila, perguntas = list(respostas), []

    def _input(pergunta: str = "") -> str:
        perguntas.append(pergunta)
        if not fila:
            raise EOFError
        return fila.pop(0)

    monkeypatch.setattr(builtins, "input", _input)
    monkeypatch.setattr(conversa.getpass, "getpass", lambda _pergunta: senha)
    return perguntas


def guardar(respostas: Respostas) -> None:
    respostas.gravar(relatorio.PASTA / "respostas.json")


def pasta_do_ensaio() -> Path:
    (pasta,) = [p for p in relatorio.PASTA.iterdir() if p.is_dir()]
    return pasta


def etapas() -> dict[str, dict[str, str]]:
    lido = json.loads((pasta_do_ensaio() / "relatorio.json").read_text(encoding="utf-8"))
    return {etapa["nome"]: etapa for etapa in lido["etapas"]}


def configuracao() -> Settings:
    return roteiro.configuracao_do_motor()


# ------------------------------------------------------------------------------------------- caminho inteiro


@pytest.mark.parametrize("regime", ["1", "2", "3"])
@pytest.mark.parametrize("cliente", [None, CLIENTE])
def test_ensaio_inteiro_em_cada_regime_sem_vazar_dado(
    pfx, monkeypatch, capsys, caplog, regime, cliente
) -> None:
    # 100301 (incidência no endereço do tomador) exige cliente; 030101 não.
    guardar(
        replace(
            BASE,
            regime=regime,
            tomador=cliente,
            inscricao_municipal="98765X",
            c_ind_op="100301" if cliente else "030101",
        )
    )
    responder(monkeypatch, "2", f'"{pfx}"', "S")
    caplog.set_level("DEBUG")

    assert roteiro.main([]) == 0

    pasta = pasta_do_ensaio()
    assert {p.name for p in pasta.iterdir()} == {
        "dps.xml",
        "dps-substituta.xml",
        "cancelamento.xml",
        "nota-de-teste.pdf",
        "relatorio.md",
        "relatorio.json",
    }
    lido = etapas()
    assert list(lido) == [
        "Certificado",
        "Revogação do certificado",
        "Cidade, regime e serviço",
        "Nota (DPS)",
        "Substituição",
        "Cancelamento",
        "PDF da nota",
        "Rede fechada",
    ]
    assert lido["Revogação do certificado"]["resultado"] == "NÃO CONFERIDA"
    assert lido["Nota (DPS)"]["leiaute"] == "1.02"

    dps, substituta, evento = (
        etree.fromstring((pasta / nome).read_bytes())
        for nome in ("dps.xml", "dps-substituta.xml", "cancelamento.xml")
    )
    for xml in (dps, substituta, evento):
        assert xml.get("versao") == "1.02"
        assert [no.text for no in xml.iter("{*}tpAmb")] == ["2"]
    assert dps.findtext(".//{*}opSimpNac") == regime
    # Só a descrição muda: o que o regime proíbe trocar continua igual.
    for tag in ("vServ", "CPF", "cTribNac", "cLocPrestacao", "dCompet"):
        assert dps.findtext(f".//{{*}}{tag}") == substituta.findtext(f".//{{*}}{tag}")
    assert dps.findtext(".//{*}xDescServ") != substituta.findtext(".//{*}xDescServ")
    assert substituta.findtext(".//{*}subst/{*}cMotivo") == "99"
    assert evento.find(".//{*}e101101") is not None
    (pagina, *_) = PdfReader(pasta / "nota-de-teste.pdf").pages
    # A faixa, e não a descrição do serviço, que termina com as mesmas palavras depois de um traço.
    assert re.search(r"(?<!- )SEM VALOR FISCAL", pagina.extract_text())

    chaves = {substituta.findtext(".//{*}chSubstda"), evento.findtext(".//{*}chNFSe")}
    assert len(chaves) == 2
    visto = capsys.readouterr()
    # Quem lê só a linha do resultado também fica sabendo o que o ensaio não confere.
    ressalva = "APROVADO (falta o que só o envio confere: revogação e cadastro)"
    assert ressalva in visto.out
    assert ressalva in (pasta / "relatorio.md").read_text(encoding="utf-8")
    publico = "".join(
        [
            (pasta / "relatorio.md").read_text(encoding="utf-8"),
            (pasta / "relatorio.json").read_text(encoding="utf-8"),
            visto.out,
            visto.err,
            caplog.text,
        ]
    )
    proibidos = [CNPJ, NOME, SENHA.decode(), "98765X", "PRIVATE KEY", "<DPS", *chaves]
    proibidos += [CLIENTE.documento, CLIENTE.nome, CLIENTE.logradouro, CLIENTE.bairro]
    for proibido in proibidos:
        assert proibido is not None
        assert proibido.lower() not in publico.lower(), proibido
    assert not re.search(r"\d{11}", publico)


def test_a_falta_de_cliente_exigido_para_antes_de_montar(pfx, monkeypatch) -> None:
    guardar(replace(BASE, c_trib_nac="170501"))
    responder(monkeypatch, "2", str(pfx), "S")
    assert roteiro.main([]) == 1
    assert etapas()["Parou aqui"]["codigo"] == "E0241"
    assert not list(pasta_do_ensaio().glob("*.xml"))


# ------------------------------------------------------------------------------------------- rede


@pytest.mark.parametrize(
    "tentar",
    [
        lambda: socket.socket(),
        lambda: socket.socketpair(),
        lambda: _socket.getaddrinfo("sefin.producaorestrita.nfse.gov.br", 443),
        lambda: _socket.gethostbyname("adn.producaorestrita.nfse.gov.br"),
        lambda: subprocess.Popen([sys.executable, "-c", ""]),
    ],
    ids=["socket", "par-de-sockets", "dns", "dns-antigo", "programa"],
)
def test_qualquer_saida_do_processo_reprova_o_ensaio(
    pfx, monkeypatch, tentar: Callable[[], object]
) -> None:
    """`_socket`: abaixo da trava da suíte, para provar a do roteiro. Mesmo engolida por quem tentou: a trava lembra e o ensaio não sai como aprovado."""

    def conferir(*_args: object) -> str:
        with pytest.raises(rede_fechada.RedeFechada):
            tentar()
        return "ok"

    monkeypatch.setattr(ensaio.certificados, "conferir", conferir)
    guardar(BASE)
    responder(monkeypatch, "2", str(pfx), "S")
    assert roteiro.main([]) == 1
    assert etapas()["Parou aqui"]["codigo"] == "REDE"
    assert "Rede fechada" not in etapas()


def test_a_trava_abre_de_novo_depois_do_ensaio() -> None:
    with rede_fechada.rede_fechada():
        pass
    socket.socket().close()


def test_a_configuracao_do_motor_ignora_ambiente_e_env(monkeypatch, tmp_path) -> None:
    (tmp_path / ".env").write_text("NFSE_ADAPTER=sefin\nENVIRONMENT=production\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NFSE_ADAPTER", "sefin")
    monkeypatch.setenv("ENVIRONMENT", "production")
    conf = CONFIGURACAO()
    assert conf.nfse_adapter == "mock"
    assert not conf.is_production
    # A suíte a define no ambiente: aceita, um certificado de raiz inventada passaria no ensaio.
    assert os.environ["CERTIFICADO_RAIZES_SINTETICAS_PEM"]
    assert conf.certificado_raizes_sinteticas_pem == ""
    assert os.environ["NFSE_ADAPTER"] == "sefin"


# ------------------------------------------------------------------------------------------- produção impossível


def test_producao_nao_entra_por_argumento(monkeypatch) -> None:
    for argumento in (["--producao"], ["--ambiente", "producao"], ["producao"]):
        with pytest.raises(SystemExit):
            roteiro.main(argumento)


def test_producao_nao_entra_pelas_respostas_guardadas(pfx, monkeypatch) -> None:
    """Um campo a mais no arquivo de respostas o invalida: o roteiro pergunta tudo de novo."""
    arquivo = relatorio.PASTA / "respostas.json"
    guardar(BASE)
    bruto = json.loads(arquivo.read_text(encoding="utf-8"))
    arquivo.write_text(json.dumps({**bruto, "ambiente": "producao"}), encoding="utf-8")
    assert Respostas.ler(arquivo) is None
    assert dados.configuracao(BASE, serie="1").ambiente is AmbienteFiscal.HOMOLOGACAO


def test_xml_de_producao_ou_de_outro_leiaute_para_o_ensaio(pfx, monkeypatch) -> None:
    monkeypatch.setattr(dados, "AMBIENTE", AmbienteFiscal.PRODUCAO)
    guardar(BASE)
    responder(monkeypatch, "2", str(pfx), "S")
    assert roteiro.main([]) == 1
    assert etapas()["Parou aqui"]["codigo"] == "AMBIENTE"
    with pytest.raises(Parada, match=r"1\.02"):
        ensaio.exigir_homologacao(b'<DPS versao="1.01"><tpAmb>2</tpAmb></DPS>')
    with pytest.raises(Parada, match="tpAmb"):
        ensaio.exigir_homologacao(b'<DPS versao="1.02"><tpAmb>2</tpAmb><tpAmb>1</tpAmb></DPS>')


# ------------------------------------------------------------------------------------------- certificado


def test_senha_errada_para_em_tres_tentativas_sem_aparecer(pfx, monkeypatch, capsys) -> None:
    responder(monkeypatch, "2", "nao-existe.pfx", str(pfx), senha="senha-errada-xyz")
    assert roteiro.main([]) == 1
    assert etapas()["Parou aqui"]["codigo"] == "SENHA"
    visto = capsys.readouterr().out
    assert visto.count("Tentativas:") == 3
    assert "senha-errada-xyz" not in visto + json.dumps(etapas())


def _certificado(chave, **campos) -> CertificadoA1:
    folha = PADRAO.titular(chave, **campos)
    return CertificadoA1.de_pfx(
        pkcs12.serialize_key_and_certificates(b"t", chave, folha, [PADRAO.ac], NoEncryption())
    )


@pytest.fixture(scope="module")
def chave_rsa() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def test_certificado_que_nao_serve_diz_por_que(chave_rsa) -> None:
    antes = datetime.now(UTC) - timedelta(days=30)
    casos = {
        "CERTIFICADO_VENCIDO": _certificado(chave_rsa, dias_validade=-1, inicio=antes),
        "SEM_CNPJ": _certificado(chave_rsa, cnpj=None),
        "CHAVE": _certificado(ec.generate_private_key(ec.SECP256R1())),
        "CADEIA": _certificado(chave_rsa, emissor=AC_ALHEIA),
    }
    for codigo, certificado in casos.items():
        with pytest.raises(Parada) as parada:
            certificados.conferir(certificado, configuracao())
        assert parada.value.codigo == codigo


@pytest.mark.parametrize(("dias", "avisa"), [(7, True), (30, True), (31, False)])
def test_avisa_quando_faltam_trinta_dias_ou_menos(chave_rsa, dias: int, avisa: bool) -> None:
    # Uma hora de folga: `dias_restantes` conta dias inteiros.
    certificado = replace(
        _certificado(chave_rsa), valido_ate=datetime.now(UTC) + timedelta(days=dias, hours=1)
    )
    assert bool(certificados.aviso_de_vencimento(certificado)) is avisa
    resumo = certificados.conferir(certificado, configuracao())
    assert (f"faltam {dias} dia" in resumo) is avisa


class Duble:
    """O Windows visto pelo roteiro: o que lista e o que entrega."""

    def __init__(self, ders: list[bytes], exportar: Callable[[bytes, str], bytes]) -> None:
        self.ders, self._exportar, self.senhas = ders, exportar, []

    def listar(self) -> list[bytes]:
        return self.ders

    def exportar(self, der: bytes, senha: str) -> bytes:
        self.senhas.append(senha)
        return self._exportar(der, senha)


def _pkcs12(chave, folha: x509.Certificate) -> Callable[[bytes, str], bytes]:
    def exportar(der: bytes, senha: str) -> bytes:
        assert der == folha.public_bytes(Encoding.DER)
        return pkcs12.serialize_key_and_certificates(
            b"t", chave, folha, None, BestAvailableEncryption(senha.encode())
        )

    return exportar


def test_certificado_instalado_lista_so_o_que_serve_e_le_na_memoria(
    chave_rsa, monkeypatch, capsys
) -> None:
    antes = datetime.now(UTC) - timedelta(days=30)
    bom = PADRAO.titular(chave_rsa)
    vencido = PADRAO.titular(chave_rsa, dias_validade=-1, inicio=antes)
    alheio = PADRAO.titular(chave_rsa, emissor=AC_ALHEIA)
    ders = [c.public_bytes(Encoding.DER) for c in (vencido, alheio, bom)] + [b"lixo"]
    duble = Duble(ders, _pkcs12(chave_rsa, bom))
    responder(monkeypatch, "1", "1")
    antes_dos_arquivos = set(relatorio.PASTA.rglob("*"))

    conf = Settings(
        _env_file=None, certificado_raizes_sinteticas_pem=PADRAO.raiz_pem + _pem(PADRAO.ac)
    )
    primeiro = certificados.obter(conf, lambda: duble)
    responder(monkeypatch, "1", "1")
    certificados.obter(conf, lambda: duble)

    assert primeiro.cnpj == CNPJ
    visto = capsys.readouterr().out
    assert visto.count("  1) e-CNPJ") == 2 and "2) e-CNPJ" not in visto
    assert "E****** T**** L***" in visto
    assert NOME not in visto and CNPJ not in visto
    assert len(set(duble.senhas)) == 2 and all(len(s) >= 40 for s in duble.senhas)
    assert not any(senha in visto for senha in duble.senhas)
    assert set(relatorio.PASTA.rglob("*")) == antes_dos_arquivos


def _pem(certificado: x509.Certificate) -> str:
    return certificado.public_bytes(Encoding.PEM).decode()


def _nao_exporta(_der: bytes, _senha: str) -> bytes:
    raise windows.ChaveNaoExportavel("0x8009000b")


def _indisponivel() -> Duble:
    raise windows.RepositorioIndisponivel("o certificado instalado só existe no Windows")


@pytest.mark.parametrize(
    ("caso", "explicacao"),
    [
        ("presa", "sem permitir a cópia da chave"),
        ("ilegivel", "não entregou"),
        ("vazio", "Não há, no seu usuário"),
        ("outro-sistema", "só existe no Windows"),
    ],
)
def test_sem_certificado_instalado_utilizavel_oferece_o_arquivo(
    chave_rsa, pfx, monkeypatch, capsys, caso: str, explicacao: str
) -> None:
    folha = PADRAO.titular(chave_rsa)
    der = [folha.public_bytes(Encoding.DER)]
    abrir = {
        "presa": lambda: Duble(der, _nao_exporta),
        "ilegivel": lambda: Duble(der, lambda _der, _senha: b"lixo"),
        "vazio": lambda: Duble([], _nao_exporta),
        "outro-sistema": _indisponivel,
    }[caso]
    escolha = ["1"] if caso in ("presa", "ilegivel") else []
    responder(monkeypatch, "1", *escolha, str(pfx))
    conf = Settings(
        _env_file=None, certificado_raizes_sinteticas_pem=PADRAO.raiz_pem + _pem(PADRAO.ac)
    )
    assert certificados.obter(conf, abrir).cnpj == CNPJ
    visto = capsys.readouterr().out
    assert explicacao in visto
    assert "arquivo .pfx" in visto


@pytest.mark.skipif(sys.platform != "win32", reason="crypt32 só existe no Windows")
@pytest.mark.parametrize("exportavel", [True, False])
def test_chamadas_do_windows_em_repositorio_de_memoria(chave_rsa, exportavel: bool) -> None:
    """As chamadas de verdade, com certificado sintético num repositório que só existe na memória.

    `PKCS12_NO_PERSIST_KEY`: nem o certificado nem a chave entram no repositório do usuário, que não é aberto.
    """
    import ctypes

    folha = PADRAO.titular(chave_rsa)
    cifra = (
        PrivateFormat.PKCS12.encryption_builder()
        .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC)
        .build(b"x")
    )
    bruto = pkcs12.serialize_key_and_certificates(b"t", chave_rsa, folha, None, cifra)

    def abrir(dll) -> int | None:
        importar = dll.PFXImportCertStore
        importar.restype = ctypes.c_void_p
        importar.argtypes = [ctypes.POINTER(windows._Blob), ctypes.c_wchar_p, ctypes.c_uint32]
        area = (ctypes.c_ubyte * len(bruto)).from_buffer_copy(bruto)
        blob = windows._Blob(len(bruto), ctypes.cast(area, ctypes.POINTER(ctypes.c_ubyte)))
        return importar(ctypes.byref(blob), "x", 0x8000 | (0x1 if exportavel else 0))

    repositorio = windows.RepositorioDoUsuario(abrir)
    der = folha.public_bytes(Encoding.DER)
    assert repositorio.listar() == [der]
    if exportavel:
        lido = CertificadoA1.de_pfx(repositorio.exportar(der, "uma-vez"), "uma-vez")
        assert lido.cnpj == CNPJ
    else:
        with pytest.raises(windows.ChaveNaoExportavel):
            repositorio.exportar(der, "uma-vez")
    with pytest.raises(windows.RepositorioIndisponivel):
        repositorio.exportar(b"outro", "uma-vez")


def test_o_repositorio_do_usuario_abre_so_para_leitura() -> None:
    """A única abertura do repositório real: conferida pelos argumentos, sem abri-lo."""
    chamadas: list[tuple[object, ...]] = []
    windows._do_usuario(SimpleNamespace(CertOpenStore=lambda *args: chamadas.append(args)))
    assert chamadas == [(10, 0, None, 0x00010000 | 0x00008000 | 0x00004000, "MY")]


# ------------------------------------------------------------------------------------------- cidade e perguntas


def test_cidade_que_nao_adere_para_o_nao_optante_e_nao_o_simples(pfx, monkeypatch) -> None:
    """Campinas usa o emissor da prefeitura. A E0039 dispensa o Simples desde 11/2026."""
    assert (
        dados.configuracao(replace(BASE, municipio="3509502"), serie="1").aderente_emissor_nacional
        is False
    )
    for regime, codigo in (("1", 1), ("3", 0)):
        guardar(replace(BASE, municipio="3509502", regime=regime))
        responder(monkeypatch, "2", str(pfx), "S")
        assert roteiro.main([]) == codigo
        pasta = pasta_do_ensaio()
        if regime == "1":
            assert etapas()["Parou aqui"]["codigo"] == "E0039"
        for arquivo in pasta.iterdir():
            arquivo.unlink()
        pasta.rmdir()


def test_cidade_sem_convenio_ativo_para(monkeypatch) -> None:
    monkeypatch.setattr(
        dados,
        "por_ibge",
        lambda _codigo: SimpleNamespace(
            status_convenio="Conveniado - Nao Ativo", emissor_nacional=False
        ),
    )
    with pytest.raises(Parada) as parada:
        dados.configuracao(BASE, serie="1")
    assert parada.value.codigo == "E0038"


def test_perguntas_repetem_ate_servir_e_guardam_as_respostas(monkeypatch, capsys) -> None:
    hoje = date(2027, 1, 1)
    opcoes = [i for i in dados.indicadores_operacao.vigentes_em(hoje) if i.codigo == "100301"]
    assert dados.exige_tomador(opcoes[0])
    perguntas = responder(
        monkeypatch,
        "Campinas",
        "Cidade Que Nao Existe/SP",
        "campinas/sp",
        "9",
        "1",
        "",
        "x" * 16,
        "12345",
        "17.01",
        "99.02.01",
        "01.07.01",
        "zzzzzz",
        "desenvolvimento",
        "1.0101.11.00",
        _numero_do_indicador("100301", hoje),
        "999999",
        "",
        "zero",
        "5000",
        "12,50",
        "11144477736",
        "111.444.777-35",
        "",
        "Ana Silva",
        "são paulo/sp",
        "01001-000",
        "Praca da Se",
        "1",
        "Se",
    )
    respostas = dados.coletar(hoje)
    assert respostas == Respostas(
        "3509502",
        "3",
        "12345",
        "010701",
        "101011100",
        "100301",
        "000001",
        "12.50",
        Tomador(CPF, "Ana Silva", "3550308", "01001000", "Praca da Se", "1", "Se"),
    )
    assert "(S/N)" in " ".join(perguntas)
    assert "não há fonte oficial" in capsys.readouterr().out
    arquivo = relatorio.PASTA / "respostas.json"
    respostas.gravar(arquivo)
    assert Respostas.ler(arquivo) == respostas


def _numero_do_indicador(codigo: str, hoje: date) -> str:
    vistos: list[str] = []
    original = dados.escolher
    try:
        dados.escolher = lambda _t, opcoes: vistos.extend(opcoes) or 0
        dados._indicador(hoje)
    finally:
        dados.escolher = original
    return str(next(i for i, opcao in enumerate(vistos, 1) if opcao.startswith(codigo)))


def test_simples_com_iss_fora_do_das_para(monkeypatch) -> None:
    responder(monkeypatch, "Campinas/SP", "1", "N")
    with pytest.raises(Parada, match="fora do DAS"):
        dados.coletar(date(2027, 1, 1))


def test_interromper_diz_que_nada_foi_enviado(monkeypatch, capsys) -> None:
    responder(monkeypatch)
    assert roteiro.main([]) == 1
    assert etapas()["Roteiro"]["codigo"] == "CANCELADO"
    assert "Nada foi enviado" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------- relatório


def test_erro_inesperado_nao_leva_o_texto_para_o_relatorio(pfx, monkeypatch, capsys) -> None:
    def quebrar(*_args: object, **_campos: object) -> None:
        raise LookupError(f"{NOME} {CNPJ}")

    monkeypatch.setattr(ensaio, "entrada_da_dps", quebrar)
    guardar(BASE)
    responder(monkeypatch, "2", str(pfx), "S")
    assert roteiro.main([]) == 1
    assert etapas()["Parou aqui"]["codigo"] == "LookupError"
    assert CNPJ not in capsys.readouterr().out


@pytest.mark.parametrize(
    "texto",
    [
        "11222333000181",
        "11.222.333/0001-81",
        "12ABC34501DE35",
        "111.444.777-35",
        "11144477735",
        "DPS350950221122233300018100001000000000000001",
        "3518701221122233300018100000000000012701000011A0B17",
        "11 222 333 0001 81",
        "11.222.333 / 0001-81",
        "111 444 777 35",
        "111\u2013444\u2013777\u201335",
        "11.222.333/0001\u201481",
        "12 ABC 345 01DE 35",
        "12abc34501de35",
        "3518 7012 2112 2233 3000 1810 0000 0000 0012 7010 0001",
        "3518 7012 212A BC34 501D E350 0000 0000 0012 7010 0001",
        "nfs3518701221122233300018100000000000012701000011a0b17",
    ],
)
def test_identificador_desconhecido_tambem_e_ocultado(texto: str) -> None:
    mascarado = relatorio.Relatorio("x", "y").mascarar(f"a nota {texto} parou")
    assert mascarado == f"a nota {relatorio.OCULTO} parou"


@pytest.mark.parametrize(
    ("texto", "restou"),
    [
        ("cpf11144477735 recusado", "[oculto] recusado"),
        ("José da Conceição & Cia", "[oculto]"),
        ("JOSE  DA CONCEICAO CIA, ok", "[oculto], ok"),
        ("jose da conceição\n& cia.", "[oculto]."),
        ("Josefa da Conceição & Cia", "Josefa da Conceição & Cia"),
    ],
)
def test_mascara_pega_letra_colada_e_nome_escrito_de_outro_jeito(texto: str, restou: str) -> None:
    registro = relatorio.Relatorio("x", "y")
    registro.esconder("José da Conceição & Cia", "&")
    assert registro.mascarar(texto) == restou


@pytest.mark.parametrize(
    ("texto", "restou"),
    [
        ("CEP 13010-000 inválido", "CEP [oculto] inválido"),
        ("CEP 13.010\u2013000", "CEP [oculto]"),
        ("inscrição 9876-5X", "inscrição [oculto]"),
        ("tomador Ana S. Cliente recusado", "tomador [oculto] recusado"),
        ("tomador A. SILVA.", "tomador [oculto]."),
        ("tomador Ana S. C.", "tomador [oculto]"),
        ("tomador A Silva Cliente", "tomador [oculto]"),
        ("Ana Cliente, ok", "[oculto], ok"),
        # Sobra de outro nome, palavra solta e começo de frase não são o nome abreviado.
        ("Analu Cliente", "Analu Cliente"),
        ("a silva e Ana", "a silva e Ana"),
        ("as notas A. S. saíram", "as notas A. S. saíram"),
        ("valor 1301 e 0000", "valor 1301 e 0000"),
    ],
)
def test_mascara_pega_hifen_que_a_pessoa_nao_digitou_e_nome_abreviado(
    texto: str, restou: str
) -> None:
    registro = relatorio.Relatorio("x", "y")
    registro.esconder("13010000", "98765X", "Ana Silva Cliente")
    assert registro.mascarar(texto) == restou


def test_mascara_poupa_data_codigo_e_palavra_parecida() -> None:
    registro = relatorio.Relatorio("x", "y")
    registro.esconder("12", "Centro", None, " ")
    assert registro.mascarar("2027-01-01 E0312 1200 CENTRO Centroavante 12") == (
        "2027-01-01 E0312 1200 [oculto] Centroavante [oculto]"
    )


def test_pasta_local_esta_fora_do_git() -> None:
    ignorado = subprocess.run(
        ["git", "check-ignore", "-q", "teste-restrita-local/x/dps.xml"],
        cwd=relatorio.RAIZ,
        check=False,
    )
    assert ignorado.returncode == 0
