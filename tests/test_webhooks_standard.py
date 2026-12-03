"""Standard Webhooks: assinatura, verificação, tolerância e rotação com janela.

O que se prova, e por que cada item importa:

- **formato do padrão**: mensagem assinada é `id.timestamp.corpo` e a assinatura é `v1,<base64>`. Um teste
  recalcula o HMAC à mão para garantir que a concatenação não mudou (mudá-la quebra todo integrador);
- **segredo**: `whsec_` + base64; segredo sem prefixo, base64 inválido ou vazio é recusado;
- **replay**: timestamp fora da tolerância é recusado, inclusive no futuro;
- **múltiplas assinaturas**: separadas por espaço; aceitar qualquer uma é o que permite rotação;
- **`verificar` devolve qual segredo conferiu** — é como o integrador sabe que ainda usa o antigo;
- **rotação**: os dois segredos valem durante 72h, só o novo depois; segredo repetido é recusado.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from datetime import UTC, datetime, timedelta

import pytest
from app.webhooks.standard import (
    CABECALHO_ASSINATURA,
    CABECALHO_ID,
    CABECALHO_TIMESTAMP,
    PREFIXO,
    AssinaturaInvalida,
    Rotacao,
    assinar,
    cabecalhos,
    de_bytes,
    gerar_segredo,
    verificar,
)

AGORA = 1_767_225_600
SEGREDO = gerar_segredo()
CORPO = b'{"evento":"nfe.autorizada","chave":"52261211222333000181570010000000011000000019"}'


class TestFormato:
    def test_segredo_tem_prefixo_e_base64(self) -> None:
        segredo = gerar_segredo()
        assert segredo.startswith(PREFIXO)
        assert len(base64.b64decode(segredo[len(PREFIXO) :])) == 32

    def test_de_bytes_formata_a_chave_crua(self) -> None:
        """O cofre guarda chave crua; o cabeçalho precisa do formato `whsec_`."""
        crua = b"\x00" * 32
        assert de_bytes(crua).startswith(PREFIXO)

    def test_de_bytes_recusa_chave_vazia(self) -> None:
        with pytest.raises(AssinaturaInvalida, match="chave vazia"):
            de_bytes(b"")

    def test_assinatura_e_base64_de_hmac_da_mensagem_do_padrao(self) -> None:
        """Recalcula à mão: `id.timestamp.corpo` — se alguém mudar a concatenação, isto quebra."""
        assinatura = assinar(SEGREDO, CORPO, entrega_id="evt_1", timestamp=AGORA)
        chave = base64.b64decode(SEGREDO[len(PREFIXO) :])
        esperado = base64.b64encode(
            hmac.new(chave, f"evt_1.{AGORA}.".encode() + CORPO, hashlib.sha256).digest()
        ).decode()
        assert assinatura == f"v1,{esperado}"

    def test_cabecalhos_do_padrao(self) -> None:
        cabecalho = cabecalhos(
            SEGREDO, CORPO, entrega_id="evt_1", evento="nfe.autorizada", timestamp=AGORA
        )
        assert cabecalho[CABECALHO_ID] == "evt_1"
        assert cabecalho[CABECALHO_TIMESTAMP] == str(AGORA)
        assert cabecalho[CABECALHO_ASSINATURA].startswith("v1,")
        assert cabecalho["webhook-event"] == "nfe.autorizada"

    def test_duas_assinaturas_separadas_por_espaco(self) -> None:
        outro = gerar_segredo()
        cabecalho = cabecalhos(
            (SEGREDO, outro), CORPO, entrega_id="evt_1", evento="x", timestamp=AGORA
        )
        partes = cabecalho[CABECALHO_ASSINATURA].split(" ")
        assert len(partes) == 2
        assert all(parte.startswith("v1,") for parte in partes)

    def test_id_vazio_nao_assina(self) -> None:
        with pytest.raises(AssinaturaInvalida, match="webhook-id"):
            assinar(SEGREDO, CORPO, entrega_id="  ", timestamp=AGORA)

    def test_timestamp_nao_positivo(self) -> None:
        with pytest.raises(AssinaturaInvalida, match="positivo"):
            assinar(SEGREDO, CORPO, entrega_id="evt_1", timestamp=0)

    def test_sem_segredo_nao_assina(self) -> None:
        with pytest.raises(AssinaturaInvalida, match="ao menos um segredo"):
            cabecalhos((), CORPO, entrega_id="evt_1", evento="x")


class TestSegredo:
    @pytest.mark.parametrize("segredo", ["abc", "whsec_", "whsec_nao-e-base64!!", "whsec_"])
    def test_segredo_invalido(self, segredo: str) -> None:
        with pytest.raises(AssinaturaInvalida):
            assinar(segredo, CORPO, entrega_id="evt_1", timestamp=AGORA)


class TestVerificacao:
    def test_aceita_assinatura_correta(self) -> None:
        assinatura = assinar(SEGREDO, CORPO, entrega_id="evt_1", timestamp=AGORA)
        assert (
            verificar(
                SEGREDO,
                CORPO,
                entrega_id="evt_1",
                timestamp=AGORA,
                assinatura=assinatura,
                agora=AGORA,
            )
            == SEGREDO
        )

    def test_recusa_corpo_alterado(self) -> None:
        assinatura = assinar(SEGREDO, CORPO, entrega_id="evt_1", timestamp=AGORA)
        with pytest.raises(AssinaturaInvalida, match="nenhuma assinatura"):
            verificar(
                SEGREDO,
                CORPO + b" ",
                entrega_id="evt_1",
                timestamp=AGORA,
                assinatura=assinatura,
                agora=AGORA,
            )

    def test_recusa_id_diferente(self) -> None:
        assinatura = assinar(SEGREDO, CORPO, entrega_id="evt_1", timestamp=AGORA)
        with pytest.raises(AssinaturaInvalida, match="nenhuma assinatura"):
            verificar(
                SEGREDO,
                CORPO,
                entrega_id="evt_2",
                timestamp=AGORA,
                assinatura=assinatura,
                agora=AGORA,
            )

    def test_recusa_replay_fora_da_tolerancia(self) -> None:
        assinatura = assinar(SEGREDO, CORPO, entrega_id="evt_1", timestamp=AGORA)
        with pytest.raises(AssinaturaInvalida, match="replay"):
            verificar(
                SEGREDO,
                CORPO,
                entrega_id="evt_1",
                timestamp=AGORA,
                assinatura=assinatura,
                agora=AGORA + 301,
            )

    def test_recusa_timestamp_no_futuro(self) -> None:
        assinatura = assinar(SEGREDO, CORPO, entrega_id="evt_1", timestamp=AGORA)
        with pytest.raises(AssinaturaInvalida, match="replay"):
            verificar(
                SEGREDO,
                CORPO,
                entrega_id="evt_1",
                timestamp=AGORA,
                assinatura=assinatura,
                agora=AGORA - 301,
            )

    def test_timestamp_nao_inteiro(self) -> None:
        with pytest.raises(AssinaturaInvalida, match="não é inteiro"):
            verificar(
                SEGREDO,
                CORPO,
                entrega_id="evt_1",
                timestamp="ontem",
                assinatura="v1,x",
                agora=AGORA,
            )

    def test_id_ausente(self) -> None:
        with pytest.raises(AssinaturaInvalida, match="webhook-id"):
            verificar(
                SEGREDO, CORPO, entrega_id="", timestamp=AGORA, assinatura="v1,x", agora=AGORA
            )

    def test_cabecalho_vazio(self) -> None:
        with pytest.raises(AssinaturaInvalida, match="vazio"):
            verificar(
                SEGREDO, CORPO, entrega_id="evt_1", timestamp=AGORA, assinatura="   ", agora=AGORA
            )

    def test_versao_desconhecida_nao_confere(self) -> None:
        assinatura = assinar(SEGREDO, CORPO, entrega_id="evt_1", timestamp=AGORA)
        with pytest.raises(AssinaturaInvalida, match="nenhuma assinatura"):
            verificar(
                SEGREDO,
                CORPO,
                entrega_id="evt_1",
                timestamp=AGORA,
                assinatura=assinatura.replace("v1,", "v2,"),
                agora=AGORA,
            )

    def test_aceita_segundo_segredo_da_rotacao(self) -> None:
        """Durante a rotação, a entrega pode chegar assinada com o segredo anterior."""
        anterior, nova = SEGREDO, gerar_segredo()
        assinatura = assinar(anterior, CORPO, entrega_id="evt_1", timestamp=AGORA)
        conferiu = verificar(
            (nova, anterior),
            CORPO,
            entrega_id="evt_1",
            timestamp=AGORA,
            assinatura=assinatura,
            agora=AGORA,
        )
        assert conferiu == anterior


class TestRotacao:
    def test_janela_aceita_os_dois(self) -> None:
        rotacao = Rotacao(
            anterior=SEGREDO, nova=gerar_segredo(), iniciada_em=datetime(2026, 12, 3, tzinfo=UTC)
        )
        assert rotacao.segredos(agora=datetime(2026, 12, 4, tzinfo=UTC)) == (
            rotacao.nova,
            rotacao.anterior,
        )

    def test_depois_da_janela_so_o_novo(self) -> None:
        rotacao = Rotacao(
            anterior=SEGREDO, nova=gerar_segredo(), iniciada_em=datetime(2026, 12, 3, tzinfo=UTC)
        )
        depois = rotacao.iniciada_em + timedelta(hours=73)
        assert rotacao.vencida(agora=depois) is True
        assert rotacao.segredos(agora=depois) == (rotacao.nova,)

    def test_fecha_em_e_72_horas(self) -> None:
        inicio = datetime(2026, 12, 3, tzinfo=UTC)
        rotacao = Rotacao(anterior=SEGREDO, nova=gerar_segredo(), iniciada_em=inicio)
        assert rotacao.fecha_em == inicio + timedelta(hours=72)

    def test_segredo_repetido_e_recusado(self) -> None:
        with pytest.raises(AssinaturaInvalida, match="diferente"):
            Rotacao(anterior=SEGREDO, nova=SEGREDO, iniciada_em=datetime.now(UTC))

    def test_segredo_invalido_e_recusado_na_construcao(self) -> None:
        with pytest.raises(AssinaturaInvalida):
            Rotacao(anterior="curto", nova=gerar_segredo(), iniciada_em=datetime.now(UTC))

    def test_sem_agora_usa_o_relogio(self) -> None:
        rotacao = Rotacao(anterior=SEGREDO, nova=gerar_segredo(), iniciada_em=datetime.now(UTC))
        assert rotacao.vencida() is False
        assert len(rotacao.segredos()) == 2
