"""Motor de retenção: o prazo sai do **dispositivo**, e o teste confere a letra da fonte.

Três coisas aqui valem mais que cobertura:

1. **o texto legal é conferido no arquivo** — se o CTN mudar (ou se eu tiver citado errado), quebra aqui;
2. **legal hold bloqueia** e diz qual processo segura;
3. **caso sem prazo determinável vai para revisão fiscal**, com exceção própria — o motor não inventa número.
"""

from __future__ import annotations

import hashlib
import html
import re
from datetime import date
from pathlib import Path

import pytest
from app.fiscal.retencao import (
    FONTES,
    POLITICAS,
    LegalHold,
    MarcoInicial,
    PoliticaRetencao,
    RevisaoFiscalNecessaria,
    TipoObrigacao,
    avaliar,
    data_elegivel,
    inicio_da_contagem,
    politica_para,
    prazo_efetivo,
)


def _texto(chave: str) -> str:
    """Texto da fonte, com espaços (inclusive NBSP) normalizados.

    O Planalto usa `\xa0` (NBSP) dentro de "§ 4º": sem normalizar, buscar "art. 173" numa frase que tem
    "art.\xa0173" falha por um caractere invisível — e o teste acusaria a lei de não dizer o que ela diz.
    """
    bruto = Path(FONTES[chave][0]).read_bytes()
    try:
        decodificado = bruto.decode("utf-8")
    except UnicodeDecodeError:
        decodificado = bruto.decode("latin-1", errors="replace")
    texto = html.unescape(re.sub(r"<[^>]+>", " ", decodificado))
    return re.sub(r"[\s\u00a0]+", " ", texto)


def politica(**extra: object) -> PoliticaRetencao:
    base: dict[str, object] = {
        "identificador": "teste",
        "versao": 1,
        "documento": "NF-e (modelo 55)",
        "tributo": "ICMS",
        "jurisdicao": "BR",
        "tipo_obrigacao": TipoObrigacao.FISCAL,
        "base_legal": "CTN art. 150, § 4º",
        "dispositivos": ("CTN art. 150, § 4º",),
        "fontes": ("ctn",),
        "marco_inicial": MarcoInicial.EMISSAO,
        "prazo_anos": 5,
    }
    base.update(extra)
    return PoliticaRetencao(**base)  # type: ignore[arg-type]


class TestFontes:
    @pytest.mark.parametrize("chave", sorted(FONTES))
    def test_hash_do_conteudo_normalizado_confere(self, chave: str) -> None:
        caminho, esperado = FONTES[chave]
        bruto = Path(caminho).read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(bruto).hexdigest() == esperado

    def test_ctn_art_150_par_4_cinco_anos_do_fato_gerador(self) -> None:
        texto = _texto("ctn")
        trecho = texto[texto.find("Art. 150") : texto.find("Art. 150") + 3000]
        assert "cinco anos, a contar da ocorrência do fato gerador" in trecho

    def test_ctn_art_150_par_5_dolo_fraude(self) -> None:
        texto = _texto("ctn")
        trecho = texto[texto.find("Art. 150") : texto.find("Art. 150") + 3400]
        assert "dolo, fraude ou simulação" in trecho
        assert "art. 173" in trecho

    def test_ctn_art_173_cinco_anos(self) -> None:
        texto = _texto("ctn")
        trecho = texto[texto.find("Art. 173") : texto.find("Art. 173") + 260]
        assert "5 (cinco) anos" in trecho

    def test_ctn_art_174_prescricao_cinco_anos(self) -> None:
        texto = _texto("ctn")
        trecho = texto[texto.find("Art. 174") : texto.find("Art. 174") + 220]
        assert "prescreve em cinco anos" in trecho

    def test_ajuste_clausula_decima_guarda_do_xml(self) -> None:
        texto = _texto("ajuste_sinief_07_05")
        trecho = texto[texto.find("Cláusula décima ") : texto.find("Cláusula décima ") + 400]
        assert "manter a NF-e em arquivo digital" in trecho
        assert "prazo estabelecido na legislação tributária" in trecho

    def test_lgpd_art_16_autoriza_conservacao(self) -> None:
        texto = _texto("lgpd")
        trecho = texto[texto.find("Art. 16") : texto.find("Art. 16") + 500]
        assert "autorizada a conservação" in trecho


class TestPolitica:
    def test_sem_dispositivo_recusa(self) -> None:
        with pytest.raises(ValueError, match="dispositivo"):
            politica(dispositivos=())

    def test_sem_fonte_recusa(self) -> None:
        with pytest.raises(ValueError, match="fonte"):
            politica(fontes=())

    def test_fonte_desconhecida_recusa(self) -> None:
        with pytest.raises(ValueError, match="fonte desconhecida"):
            politica(fontes=("inventada",))

    def test_prazo_zero_recusa(self) -> None:
        with pytest.raises(ValueError, match="ao menos 1 ano"):
            politica(prazo_anos=0)

    def test_vigencia(self) -> None:
        p = politica(vigencia_inicio=date(2027, 1, 1))
        assert p.vigente_em(date(2026, 12, 31)) is False
        assert p.vigente_em(date(2027, 1, 1)) is True

    def test_vigencia_com_fim(self) -> None:
        p = politica(vigencia_inicio=date(2027, 1, 1), vigencia_fim=date(2027, 12, 31))
        assert p.vigente_em(date(2027, 12, 31)) is True
        assert p.vigente_em(date(2028, 1, 1)) is False

    def test_catalogo_tem_politica_da_nfe(self) -> None:
        p = politica_para("NF-e (modelo 55)")
        assert p.identificador == "nfe-55-federal"
        assert p.prazo_anos == 5

    def test_documento_sem_politica_vai_para_revisao(self) -> None:
        with pytest.raises(RevisaoFiscalNecessaria, match="sem política de retenção vigente"):
            politica_para("CT-e (modelo 57)")

    def test_catalogo_nao_tem_politica_duplicada_vigente(self) -> None:
        vistos: set[tuple[str, int]] = set()
        for item in POLITICAS:
            chave = (item.documento, item.versao)
            assert chave not in vistos, f"política duplicada: {chave}"
            vistos.add(chave)


class TestContagem:
    def test_marco_emissao(self) -> None:
        assert inicio_da_contagem(politica(), emitido_em=date(2026, 5, 10)) == date(2026, 5, 10)

    def test_marco_exercicio_seguinte(self) -> None:
        p = politica(marco_inicial=MarcoInicial.EXERCICIO_SEGUINTE)
        assert inicio_da_contagem(p, emitido_em=date(2026, 12, 31)) == date(2027, 1, 1)

    def test_marco_autorizacao_sem_data_vai_para_revisao(self) -> None:
        p = politica(marco_inicial=MarcoInicial.AUTORIZACAO)
        with pytest.raises(RevisaoFiscalNecessaria, match="autorização"):
            inicio_da_contagem(p, emitido_em=date(2026, 5, 10))

    def test_marco_autorizacao_com_data(self) -> None:
        p = politica(marco_inicial=MarcoInicial.AUTORIZACAO)
        assert inicio_da_contagem(
            p, emitido_em=date(2026, 5, 10), autorizado_em=date(2026, 5, 11)
        ) == date(2026, 5, 11)

    def test_marco_constituicao_definitiva_vai_para_revisao(self) -> None:
        p = politica(marco_inicial=MarcoInicial.CONSTITUICAO_DEFINITIVA)
        with pytest.raises(RevisaoFiscalNecessaria, match="constituição definitiva"):
            inicio_da_contagem(p, emitido_em=date(2026, 5, 10))

    def test_data_elegivel_e_o_exercicio_seguinte_ao_prazo(self) -> None:
        assert data_elegivel(politica(), inicio=date(2026, 5, 10)) == date(2032, 1, 1)


class TestAvaliacao:
    def test_dentro_do_prazo_nao_elimina(self) -> None:
        resultado = avaliar(politica(), emitido_em=date(2026, 5, 10), hoje=date(2031, 12, 31))
        assert resultado.eliminavel is False
        assert resultado.data_elegivel == date(2032, 1, 1)
        assert "prazo de guarda legal em curso" in (resultado.motivo_bloqueio or "")
        assert resultado.dispositivos == ("CTN art. 150, § 4º",)

    def test_no_limite_elimina(self) -> None:
        resultado = avaliar(politica(), emitido_em=date(2026, 5, 10), hoje=date(2032, 1, 1))
        assert resultado.eliminavel is True
        assert resultado.motivo_bloqueio is None

    def test_legal_hold_bloqueia_mesmo_fora_do_prazo(self) -> None:
        resultado = avaliar(
            politica(),
            emitido_em=date(2020, 1, 1),
            hoje=date(2030, 1, 1),
            holds=(
                LegalHold(
                    identificador="h1",
                    motivo="fiscalização",
                    desde=date(2029, 5, 1),
                    processo="PA 123",
                ),
            ),
        )
        assert resultado.eliminavel is False
        assert resultado.suspenso_por == "h1"
        assert "legal hold" in (resultado.motivo_bloqueio or "")
        assert resultado.detalhes["processo"] == "PA 123"

    def test_hold_inativo_nao_bloqueia(self) -> None:
        resultado = avaliar(
            politica(),
            emitido_em=date(2020, 1, 1),
            hoje=date(2030, 1, 1),
            holds=(
                LegalHold(
                    identificador="h1", motivo="encerrado", desde=date(2027, 1, 1), ativo=False
                ),
            ),
        )
        assert resultado.eliminavel is True

    def test_suspensao_empurra_o_limite(self) -> None:
        base = avaliar(politica(), emitido_em=date(2026, 1, 1), hoje=date(2032, 1, 1))
        suspenso = avaliar(
            politica(),
            emitido_em=date(2026, 1, 1),
            hoje=date(2032, 1, 1),
            suspensao=(date(2028, 1, 1), date(2028, 12, 31)),
        )
        assert suspenso.data_elegivel is not None and base.data_elegivel is not None
        assert suspenso.data_elegivel > base.data_elegivel
        assert suspenso.eliminavel is False

    def test_suspensao_invertida_nao_antecipa(self) -> None:
        """Data final antes da inicial é dado ruim: não pode **encurtar** prazo legal."""
        base = avaliar(politica(), emitido_em=date(2026, 1, 1), hoje=date(2032, 1, 1))
        estranha = avaliar(
            politica(),
            emitido_em=date(2026, 1, 1),
            hoje=date(2032, 1, 1),
            suspensao=(date(2028, 12, 31), date(2028, 1, 1)),
        )
        assert estranha.data_elegivel == base.data_elegivel

    def test_dolo_muda_o_marco_para_exercicio_seguinte(self) -> None:
        normal = avaliar(politica(), emitido_em=date(2026, 5, 10), hoje=date(2026, 5, 10))
        com_dolo = avaliar(
            politica(),
            emitido_em=date(2026, 5, 10),
            hoje=date(2026, 5, 10),
            dolo_fraude_simulacao=True,
        )
        assert com_dolo.marco == date(2027, 1, 1)
        assert com_dolo.data_elegivel is not None and normal.data_elegivel is not None
        assert com_dolo.data_elegivel > normal.data_elegivel
        assert "CTN art. 150, § 5º" in com_dolo.dispositivos


class TestPisoLegal:
    def test_configuracao_nao_reduz_prazo_legal(self) -> None:
        assert prazo_efetivo(politica(), configurado_anos=1) == 5

    def test_configuracao_pode_aumentar(self) -> None:
        assert prazo_efetivo(politica(), configurado_anos=10) == 10

    def test_sem_configuracao_usa_a_politica(self) -> None:
        assert prazo_efetivo(politica()) == 5

    def test_politica_sem_piso_aceita_configuracao_menor(self) -> None:
        p = politica(piso_legal=False)
        assert prazo_efetivo(p, configurado_anos=1) == 1
