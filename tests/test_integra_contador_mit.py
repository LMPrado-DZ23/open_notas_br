"""MIT pelo Integra Contador (encerrar apuração, situação, consultar e listar) contra o simulador.

O que se prova: o encerramento é ato com confirmação e `Idempotency-Key`, nunca sai duas vezes, e só vale como
aceito com a mensagem `MSG_0024` (200 sem ela fica indeterminado); o encerramento é assíncrono (a situação segue o
protocolo); a resposta perdida conclui pelo `idApuracao` novo no período e, sem ele, nada reenvia sozinho; as
regras de obrigatoriedade da tabela barram antes de gastar; o MIT é só de pessoa jurídica; o outro tenant não vê
apuração alheia.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from app.integra_contador import catalogo, contratos
from app.integra_contador.cliente import RecusaDefinitiva, Resposta
from app.integra_contador.simulador import SimuladorIntegraContador
from app.integra_contador.simulador_base import Recusa

from tests.test_integra_contador_cliente import CHAVE, CONTRATANTE, SEGREDO
from tests.test_integra_contador_rotas import (
    CONTRIBUINTE,
    _envios,
    _simulador,
    _tenant,
    configuracao,
)
from tests.test_integra_contador_servicos import (
    _consultar,
    _Falha,
    _pronto,
    _reconciliar,
    _transmitir,
)

__all__ = ["configuracao"]

CPF_RESPONSAVEL = "12345678900"
SEM_MOVIMENTO: dict[str, Any] = {
    "servico": "ENCAPURACAO314",
    "PeriodoApuracao": {"MesApuracao": 8, "AnoApuracao": 2025},
    "DadosIniciais": {
        "SemMovimento": True,
        "QualificacaoPj": 11,
        "ResponsavelApuracao": {"CpfResponsavel": CPF_RESPONSAVEL},
    },
    "TransmissaoImediata": False,
}
#: Exemplo oficial da página (apuração de 12/2025, com movimento, sem evento especial).
COM_MOVIMENTO: dict[str, Any] = {
    "servico": "ENCAPURACAO314",
    "PeriodoApuracao": {"MesApuracao": 12, "AnoApuracao": 2025},
    "DadosIniciais": {
        "SemMovimento": False,
        "QualificacaoPj": 2,
        "TributacaoLucro": 2,
        "VariacoesMonetarias": 1,
        "RegimePisCofins": 1,
        "ResponsavelApuracao": {
            "CpfResponsavel": CPF_RESPONSAVEL,
            "RegistroCrc": {"UfRegistro": "SP", "NumRegistro": "123456O3TMG"},
        },
    },
    "Debitos": {
        "Irpj": {
            "ListaDebitos": [{"IdDebito": 1, "CodigoDebito": "159901", "ValorDebito": "24000.00"}]
        },
        "Csll": {
            "ListaDebitos": [{"IdDebito": 2, "CodigoDebito": "203001", "ValorDebito": "14000.00"}]
        },
        "Iof": {
            "ListaDebitos": [
                {"IdDebito": 3, "CodigoDebito": "115003", "PaDebito": 3, "ValorDebito": "4000.00"},
                {
                    "IdDebito": 4,
                    "CodigoDebito": "402802",
                    "PaDebito": 1,
                    "CodigoMunicipioOuro": "3550308",
                    "ValorDebito": "880.00",
                },
            ]
        },
        "Cofins": {
            "ListaDebitos": [{"IdDebito": 5, "CodigoDebito": "585601", "ValorDebito": "1000.00"}]
        },
        "ContribuicoesDiversas": {
            "ListaDebitos": [
                {
                    "IdDebito": 6,
                    "CodigoDebito": "874101",
                    "CnpjEstabelecimento": "000100",
                    "ValorDebito": "300.00",
                }
            ]
        },
    },
    "ListaSuspensoes": [
        {
            "TipoSuspensao": 2,
            "MotivoSuspensao": 1,
            "ComDeposito": True,
            "NumeroProcesso": "98765431220251017777",
            "ProcessoTerceiro": False,
            "DataDecisao": 20240920,
            "VaraJudiciaria": 1,
            "CodigoMunicipioSj": "5002704",
            "ListaDebitosSuspensos": [
                {"IdDebitoSuspenso": 3, "ValorSuspenso": "2000.00"},
                {"IdDebitoSuspenso": 5, "ValorSuspenso": "800.00"},
            ],
        },
        {
            "TipoSuspensao": 1,
            "NumeroProcesso": "12345987654202450",
            "ListaDebitosSuspensos": [{"IdDebitoSuspenso": 6, "ValorSuspenso": "300.00"}],
        },
    ],
}
#: Exemplo oficial com eventos especiais (cisão parcial e incorporadora) e débitos após o evento.
COM_EVENTOS: dict[str, Any] = {
    "servico": "ENCAPURACAO314",
    "PeriodoApuracao": {"MesApuracao": 2, "AnoApuracao": 2025},
    "ListaEventosEspeciais": [
        {"IdEvento": 1, "DiaEvento": 8, "TipoEvento": 4},
        {"IdEvento": 2, "DiaEvento": 18, "TipoEvento": 6},
    ],
    "DadosIniciais": {
        "SemMovimento": False,
        "QualificacaoPj": 1,
        "TributacaoLucro": 1,
        "VariacoesMonetarias": 2,
        "RegimePisCofins": 3,
        "ResponsavelApuracao": {
            "CpfResponsavel": CPF_RESPONSAVEL,
            "TelResponsavel": {"Ddd": "31", "NumTelefone": "999999999"},
            "EmailResponsavel": "responsavel@mail.com",
        },
    },
    "Debitos": {
        "BalancoLucroReal": False,
        "Irpj": {
            "ListaDebitos": [
                {
                    "IdDebito": 1,
                    "CodigoDebito": "243001",
                    "AnoDebito": 2024,
                    "ValorDebito": "3000.00",
                },
                {
                    "IdDebito": 2,
                    "CodigoDebito": "243010",
                    "AnoPostergado": 2020,
                    "ValorDebito": "1000.00",
                },
            ],
            "ListaDebitosAposEvento": [
                {
                    "IdDebito": 3,
                    "IdEventoDebito": 2,
                    "CodigoDebito": "236201",
                    "ValorDebito": "6000.00",
                },
                {
                    "IdDebito": 4,
                    "IdEventoDebito": 2,
                    "CodigoDebito": "236208",
                    "CnpjScp": "12345678000195",
                    "ValorDebito": "2000.00",
                },
            ],
        },
        "Csll": {
            "ListaDebitosAposEvento": [
                {
                    "IdDebito": 5,
                    "IdEventoDebito": 2,
                    "CodigoDebito": "248401",
                    "ValorDebito": "5000.00",
                }
            ]
        },
        "RetPagamentoUnificado": {
            "ListaDebitos": [
                {
                    "IdDebito": 6,
                    "CodigoDebito": "409501",
                    "CnpjIncorporacao": "002112",
                    "ValorDebito": "10000.00",
                }
            ],
            "ListaDebitosAposEvento": [
                {
                    "IdDebito": 7,
                    "IdEventoDebito": 1,
                    "CodigoDebito": "106802",
                    "ValorDebito": "8000.00",
                }
            ],
        },
    },
}


APAGAR = object()


async def _encerrar(cliente, tenant, chave: str, pedido: dict[str, Any], referencia: str | None):
    return await _transmitir(cliente, tenant, chave, pedido, referencia)


def _variar(base: dict[str, Any], *edicoes: tuple[str, Any]) -> dict[str, Any]:
    """Cópia de `base` com os campos dos caminhos (separados por `.`) trocados; `APAGAR` tira o campo."""
    copia = copy.deepcopy(base)
    for caminho, valor in edicoes:
        alvo: Any = copia
        *pais, ultimo = caminho.split(".")
        for parte in pais:
            alvo = alvo[int(parte)] if isinstance(alvo, list) else alvo[parte]
        chave: Any = int(ultimo) if isinstance(alvo, list) else ultimo
        if valor is APAGAR:
            del alvo[chave]
        else:
            alvo[chave] = valor
    return copia


# -- encerramento e acompanhamento ----------------------------------------------------------------------------------


async def test_encerrar_sem_movimento_e_acompanhar_pelo_protocolo(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    sem_confirmar = await _encerrar(cliente, tenant, "m-1", SEM_MOVIMENTO, None)
    assert sem_confirmar.json()["codigo"] == "INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE"
    assert _envios(simulador, "ENCAPURACAO314") == 0
    feita = await _encerrar(cliente, tenant, "m-1", SEM_MOVIMENTO, "202508")
    assert feita.status_code == 200, feita.text
    corpo = feita.json()
    assert corpo["situacao"] == "concluida"
    assert corpo["periodo_apuracao"] == "202508"
    assert corpo["mensagens"][1]["codigo"] == "[Sucesso-MIT-MSG_0024]"
    assert corpo["numero_declaracao"] == "0"
    protocolo = corpo["dados"]["protocoloEncerramento"]
    repetida = await _encerrar(cliente, tenant, "m-1", SEM_MOVIMENTO, "202508")
    assert repetida.json()["operacao_id"] == corpo["operacao_id"]
    assert _envios(simulador, "ENCAPURACAO314") == 1

    simulador.servicos.mit.encerrando = 1
    pedido = {"servico": "SITUACAOENC315", "protocoloEncerramento": protocolo}
    em_curso = await _consultar(cliente, tenant, pedido)
    assert em_curso.json()["dados"]["textoSituacao"] == "ENCERRAMENTO_EM_CURSO"
    encerrada = await _consultar(cliente, tenant, pedido)
    assert encerrada.json()["dados"]["situacaoApuracao"] == 3
    assert encerrada.json()["dados"]["dataEncerramento"] == "20270101"
    # Encerrada, a situação não muda mais.
    de_novo_encerrada = await _consultar(cliente, tenant, pedido)
    assert de_novo_encerrada.json()["dados"] == encerrada.json()["dados"]
    # `/Apoiar`: o gratuito.
    assert ("Apoiar", "SITUACAOENC315") in simulador.chamadas
    de_novo = await _encerrar(cliente, tenant, "m-2", SEM_MOVIMENTO, "202508")
    assert de_novo.json()["numero_declaracao"] == "1"  # ENCERRADA não impede a retificação


async def test_apuracoes_do_exemplo_oficial_com_movimento_e_com_eventos(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    com_movimento = await _encerrar(cliente, tenant, "c-1", COM_MOVIMENTO, "202512")
    assert com_movimento.status_code == 200, com_movimento.text
    com_eventos = await _encerrar(cliente, tenant, "c-2", COM_EVENTOS, "202502")
    assert com_eventos.status_code == 200, com_eventos.text
    enviado = simulador.servicos.mit.apuracoes[CONTRIBUINTE]
    assert [a["periodo"] for a in enviado] == ["202512", "202502"]
    assert enviado[0]["valorTotalApurado"] == 44180
    assert enviado[1]["eventoEspecial"] is True
    # O objeto vai à Receita como veio: números com 2 casas e as chaves da página.
    assert (
        enviado[0]["dados"]["Debitos"]["Iof"]["ListaDebitos"][1]["CodigoMunicipioOuro"] == "3550308"
    )

    lista = await _consultar(
        cliente, tenant, {"servico": "LISTAAPURACOES317", "anoApuracao": 2025, "mesApuracao": 12}
    )
    assert [a["idApuracao"] for a in lista.json()["dados"]["Apuracoes"]] == [0]
    assert lista.json()["dados"]["Apuracoes"][0]["periodoApuracao"] == "202512"
    do_ano = await _consultar(
        cliente, tenant, {"servico": "LISTAAPURACOES317", "anoApuracao": 2025}
    )
    assert [a["idApuracao"] for a in do_ano.json()["dados"]["Apuracoes"]] == [0, 1]
    encerrando = await _consultar(
        cliente,
        tenant,
        {"servico": "LISTAAPURACOES317", "anoApuracao": 2025, "situacaoApuracao": 4},
    )
    assert len(encerrando.json()["dados"]["Apuracoes"]) == 2
    encerradas = await _consultar(
        cliente,
        tenant,
        {"servico": "LISTAAPURACOES317", "anoApuracao": 2025, "situacaoApuracao": 3},
    )
    assert encerradas.json()["dados"] is None
    assert encerradas.json()["mensagens"][0]["codigo"] == "[Aviso-MIT-MSG_0025]"
    detalhe = await _consultar(cliente, tenant, {"servico": "CONSAPURACAO316", "idApuracao": 1})
    assert detalhe.json()["dados"]["dadosApuracaoMit"][0]["PeriodoApuracao"]["MesApuracao"] == 2


async def test_apuracao_em_edicao_e_sobrescrita_e_em_encerramento_nao_aceita_outra(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.servicos.mit.apuracoes[CONTRIBUINTE] = [
        {
            "periodo": "202508",
            "idApuracao": 7,
            "situacao": 2,
            "dataEncerramento": "",
            "eventoEspecial": False,
            "valorTotalApurado": 0,
            "protocolo": "P",
            "dados": {},
        }
    ]
    sobrescrita = await _encerrar(cliente, tenant, "o-1", SEM_MOVIMENTO, "202508")
    assert sobrescrita.json()["numero_declaracao"] == "8"
    assert [a["idApuracao"] for a in simulador.servicos.mit.apuracoes[CONTRIBUINTE]] == [8]
    em_curso = await _encerrar(cliente, tenant, "o-2", SEM_MOVIMENTO, "202508")
    assert em_curso.status_code == 422
    assert em_curso.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-MIT-MSG_0036"


async def test_200_sem_o_aceite_msg_0024_fica_indeterminado_e_conclui_pelo_idapuracao(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.servicos.mit.sem_aceite = True
    sem_aceite = await _encerrar(cliente, tenant, "a-1", SEM_MOVIMENTO, "202508")
    assert sem_aceite.status_code == 504
    assert sem_aceite.json()["codigo"] == "INTEGRA_CONTADOR_RESULTADO_INDETERMINADO"
    operacao_id = sem_aceite.json()["operacao_id"]
    # Nenhuma outra apuração do período sai sem prova do que esta fez.
    assert (await _encerrar(cliente, tenant, "a-2", SEM_MOVIMENTO, "202508")).status_code == 409
    reconciliada = await _reconciliar(cliente, tenant, operacao_id)
    assert reconciliada.json()["situacao"] == "concluida"
    assert reconciliada.json()["numero_declaracao"] == "0"
    assert reconciliada.json()["prova"]["corpo"]
    assert _envios(simulador, "ENCAPURACAO314") == 1


async def test_resposta_perdida_depois_do_envio_conclui_pela_lista(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("ENCAPURACAO314", 504, depois=True)
    perdida = await _encerrar(cliente, tenant, "p-1", COM_MOVIMENTO, "202512")
    assert perdida.status_code == 504
    reconciliada = await _reconciliar(cliente, tenant, perdida.json()["operacao_id"])
    assert reconciliada.json()["situacao"] == "concluida"
    assert reconciliada.json()["numero_declaracao"] == "0"
    assert _envios(simulador, "ENCAPURACAO314") == 1


async def test_encerramento_que_nao_chegou_nao_conclui_nem_reenvia_sozinho(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("ENCAPURACAO314", None)  # cai antes de a Receita processar
    perdida = await _encerrar(cliente, tenant, "n-1", SEM_MOVIMENTO, "202508")
    assert perdida.status_code == 504
    operacao_id = perdida.json()["operacao_id"]
    ainda = await _reconciliar(cliente, tenant, operacao_id)
    assert ainda.json()["situacao"] == "indeterminada"
    assert ainda.json()["aviso"]
    assert _envios(simulador, "ENCAPURACAO314") == 1
    liberada = await _reconciliar(cliente, tenant, operacao_id, liberar_reenvio=True)
    assert liberada.json()["situacao"] == "nao_enviada"
    reenviada = await _encerrar(cliente, tenant, "n-1", SEM_MOVIMENTO, "202508")
    assert reenviada.json()["situacao"] == "concluida"
    assert _envios(simulador, "ENCAPURACAO314") == 2


# -- entrada fora da página ------------------------------------------------------------------------------------------


def _casos_fora_da_pagina() -> list[Any]:
    sem, com, eventos = SEM_MOVIMENTO, COM_MOVIMENTO, COM_EVENTOS
    irrf = {"ListaDebitos": [{"IdDebito": 7, "CodigoDebito": "561001", "ValorDebito": "1.00"}]}
    return [
        _variar(sem, ("TransmissaoImediata", APAGAR)),  # obrigatório sem movimento
        _variar(  # MSG_0004: só esta regra recusa (Cofins vale para qualquer qualificação)
            sem,
            ("DadosIniciais.QualificacaoPj", 2),
            (
                "Debitos",
                {
                    "Cofins": {
                        "ListaDebitos": [
                            {"IdDebito": 1, "CodigoDebito": "585601", "ValorDebito": "1.00"}
                        ]
                    }
                },
            ),
        ),
        _variar(sem, ("ListaSuspensoes", com["ListaSuspensoes"])),
        _variar(sem, ("DadosIniciais.QualificacaoPj", 13)),
        _variar(sem, ("DadosIniciais.ResponsavelApuracao.CpfResponsavel", "123")),
        _variar(sem, ("PeriodoApuracao.MesApuracao", 13)),
        _variar(sem, ("ListaEventosEspeciais", [])),
        _variar(com, ("TransmissaoImediata", False)),  # MSG_0020
        _variar(com, ("Debitos", APAGAR)),  # MSG_0005
        _variar(com, ("Debitos", {})),
        _variar(com, ("DadosIniciais.VariacoesMonetarias", APAGAR)),
        _variar(com, ("DadosIniciais.TributacaoLucro", APAGAR)),
        _variar(
            com, ("DadosIniciais.QualificacaoPj", 9), ("DadosIniciais.RegimePisCofins", APAGAR)
        ),
        _variar(com, ("DadosIniciais.QualificacaoPj", 11)),  # Irpj não existe para 11 (MSG_0035)
        _variar(com, ("DadosIniciais.QualificacaoPj", 9), ("Debitos.Irrf", irrf)),
        _variar(com, ("Debitos.Irpj.ListaDebitos.0.IdDebito", 9)),  # sequência (MSG_0009)
        _variar(com, ("Debitos.Iof.ListaDebitos.1.CodigoMunicipioOuro", APAGAR)),
        _variar(com, ("Debitos.Irpj", {})),  # grupo sem nenhuma lista
        _variar(com, ("Debitos.Irpj", {"ListaDebitos": []})),
        _variar(com, ("Debitos.Irpj.ListaDebitos.0.ValorDebito", "1.234")),
        _variar(com, ("Debitos.Irpj.ListaDebitos.0.CodigoDebito", "1599")),
        _variar(com, ("ListaEventosEspeciais", eventos["ListaEventosEspeciais"])),  # MSG_0016
        _variar(com, ("ListaSuspensoes.0.ListaDebitosSuspensos.0.IdDebitoSuspenso", 99)),
        _variar(com, ("ListaSuspensoes.0.VaraJudiciaria", APAGAR)),
        _variar(com, ("ListaSuspensoes.0.ComDeposito", APAGAR)),
        _variar(com, ("ListaSuspensoes.0.NumeroProcesso", "123")),
        _variar(eventos, ("ListaEventosEspeciais.1.IdEvento", 3)),  # sequência
        _variar(eventos, ("ListaEventosEspeciais.1.DiaEvento", 8)),  # dia repetido
        _variar(eventos, ("ListaEventosEspeciais.1.DiaEvento", 5)),  # fora de ordem
        _variar(
            eventos,
            ("ListaEventosEspeciais.0.TipoEvento", 2),
            ("ListaEventosEspeciais.1.TipoEvento", 3),
        ),  # débito após evento sem evento do tipo 4 ou 6
        _variar(eventos, ("Debitos.Irpj.ListaDebitosAposEvento.0.IdEventoDebito", 5)),  # MSG_0011
        _variar(eventos, ("Debitos.Irpj.ListaDebitosAposEvento.0.IdEventoDebito", APAGAR)),
    ]


@pytest.mark.parametrize("pedido", _casos_fora_da_pagina())
async def test_encerramento_fora_da_pagina_nao_sai(
    cliente, configuracao, pedido: dict[str, Any]
) -> None:
    tenant = await _pronto(cliente)
    resposta = await _encerrar(cliente, tenant, "f-1", pedido, "202501")
    assert resposta.status_code == 422, resposta.text
    assert "CONFIRMACAO_AUSENTE" not in resposta.text
    assert _envios(_simulador(tenant), "ENCAPURACAO314") == 0


@pytest.mark.parametrize(
    "pedido",
    [
        {"servico": "SITUACAOENC315"},
        {"servico": "SITUACAOENC315", "protocoloEncerramento": ""},
        {"servico": "CONSAPURACAO316"},
        {"servico": "CONSAPURACAO316", "idApuracao": -1},
        {"servico": "LISTAAPURACOES317"},
        {"servico": "LISTAAPURACOES317", "anoApuracao": 2025, "mesApuracao": 13},
        {"servico": "LISTAAPURACOES317", "anoApuracao": 2025, "situacaoApuracao": 5},
    ],
)
async def test_consulta_do_mit_fora_da_pagina_nao_sai(
    cliente, configuracao, pedido: dict[str, Any]
) -> None:
    tenant = await _pronto(cliente)
    assert (await _consultar(cliente, tenant, pedido)).status_code == 422
    assert _simulador(tenant).chamadas == []


async def test_mit_so_aceita_pessoa_juridica(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    por_cpf = await _consultar(
        cliente,
        tenant,
        {"servico": "LISTAAPURACOES317", "anoApuracao": 2025},
        contribuinte="52998224725",
    )
    assert por_cpf.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-ICGERENCIADOR-043"
    # A transmissão só aceita CNPJ de qualquer modo.
    corpo = {
        "ambiente": "simulacao",
        "contribuinte": "52998224725",
        "pedido": SEM_MOVIMENTO,
        "confirmacao": {"contribuinte": "52998224725", "referencia": "202508"},
    }
    assert (
        await cliente.post(
            "/v1/integra-contador/transmissoes",
            json=corpo,
            headers={"X-API-Key": tenant["X-API-Key"], "Idempotency-Key": "cpf-1"},
        )
    ).status_code == 422


async def test_mit_consulta_apuracao_alheia_ou_inexistente(cliente, configuracao) -> None:
    tenant_a = await _pronto(cliente)
    feita = await _encerrar(cliente, tenant_a, "iso-1", SEM_MOVIMENTO, "202508")
    assert feita.status_code == 200
    sem_credencial = await _tenant(cliente)
    recusa = await _encerrar(cliente, sem_credencial, "iso-1", SEM_MOVIMENTO, "202508")
    assert recusa.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
    tenant_b = await _pronto(cliente)
    inexistente = await _consultar(
        cliente, tenant_b, {"servico": "CONSAPURACAO316", "idApuracao": 0}
    )
    assert inexistente.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-MIT-MSG_0023"
    propria = await _encerrar(cliente, tenant_b, "iso-1", SEM_MOVIMENTO, "202508")
    assert propria.json()["operacao_id"] != feita.json()["operacao_id"]
    # Cada simulador é de um tenant: o `idApuracao` do A não aparece no B. A mensagem de apuração de outro
    # contribuinte (`MSG_0032`) vem do mesmo tenant com outro CNPJ.
    _simulador(tenant_b).servicos.mit.apuracoes["22333444000181"] = list(
        _simulador(tenant_a).servicos.mit.apuracoes[CONTRIBUINTE]
    )
    alheia = await _consultar(cliente, tenant_b, {"servico": "CONSAPURACAO316", "idApuracao": 0})
    assert alheia.status_code == 200  # a do próprio CNPJ do B, criada acima
    _simulador(tenant_b).servicos.mit.apuracoes[CONTRIBUINTE].clear()
    de_outro = await _consultar(cliente, tenant_b, {"servico": "CONSAPURACAO316", "idApuracao": 0})
    assert de_outro.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-MIT-MSG_0032"


# -- índice, número e simulador, direto -------------------------------------------------------------------------------


def _resposta(dados: Any) -> Resposta:
    return Resposta(200, (), dados, "{}", "0" * 64)


class _Lista:
    def __init__(self, dados: Any) -> None:
        self.dados = dados

    async def __call__(self, servico: Any, dados: dict[str, Any]) -> Resposta:
        assert servico is catalogo.LISTAR_APURACOES_MIT
        assert dados == {"anoApuracao": 2025, "mesApuracao": 8}
        return _resposta(self.dados)


async def test_indice_do_mit_lista_os_idapuracao_do_periodo() -> None:
    lista = {"Apuracoes": [{"idApuracao": 1}, {"idApuracao": 0}, {"sem": "id"}, "x"]}
    assert await contratos._indice_mit(_Lista(lista), "202508") == {"apuracoes": ["0", "1"]}
    assert await contratos._indice_mit(_Lista(None), "202508") == {"apuracoes": []}
    assert await contratos._indice_mit(_Falha("[Aviso-MIT-MSG_0025]"), "202508") == {
        "apuracoes": []
    }
    with pytest.raises(RecusaDefinitiva):
        await contratos._indice_mit(_Falha("[EntradaIncorreta-MIT-MSG_0003]"), "202508")


def test_numero_da_apuracao_aceita_o_zero() -> None:
    assert contratos._id_apuracao({"idApuracao": 0}) == "0"
    assert contratos._id_apuracao({}) is None
    assert contratos._id_apuracao(None) is None


def _sim() -> SimuladorIntegraContador:
    return SimuladorIntegraContador(
        consumer_key=CHAVE, consumer_secret=SEGREDO, contratante=CONTRATANTE
    )


def _codigo(acao: Any) -> str:
    with pytest.raises(Recusa) as erro:
        acao()
    return erro.value.codigo


def test_simulador_recusas_da_pagina_de_mensagens() -> None:
    sim = _sim()
    assert _codigo(lambda: sim._mit_encerrar(CONTRIBUINTE, {})) == "EntradaIncorreta-MIT-MSG_0002"
    assert _codigo(lambda: sim._mit_situacao(CONTRIBUINTE, {"protocoloEncerramento": "x"})) == (
        "EntradaIncorreta-MIT-MSG_0003"
    )
    assert _codigo(lambda: sim._mit_consultar(CONTRIBUINTE, {"idApuracao": 5})) == (
        "EntradaIncorreta-MIT-MSG_0023"
    )


def test_servicos_do_mit_no_catalogo() -> None:
    ids = {s.id_servico: s for s in catalogo.SERVICOS if s.id_sistema == "MIT"}
    assert set(ids) == {"ENCAPURACAO314", "SITUACAOENC315", "CONSAPURACAO316", "LISTAAPURACOES317"}
    assert ids["SITUACAOENC315"].tipo is catalogo.TipoCaminho.APOIAR
    assert ids["ENCAPURACAO314"].aceite == "MSG_0024"
    assert all(not s.procuracao for s in ids.values())  # não consta da tabela Serviços x Procuração
