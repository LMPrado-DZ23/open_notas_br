"""Compra governamental na NF-e (`ide/gCompraGov`, grupo BB) e o que ela muda no resto da nota.

Norma: NT 2025.002-RTC v1.61, seção 7, e NT 2026.008 v1.02, seção 3 (`sources/oficiais/nfe-rtc-v161-2026-12-14/` e
`sources/oficiais/nfe-2027-2026-12-22/`). As regras do IBS e da CBS do item estão em `app.rtc.nfe`.

| Assunto | Regra (rejeição) |
|---|---|
| grupo vedado na NFC-e | BB01-10 (1006) |
| `refDFeAnt` pelo tipo da operação | BB05-10 a BB05-50 (1195 a 1199) |
| chave do documento anterior | BB05-70 a BB05-140 (1204 a 1211), BB05-160 (1213), BB05-180 (1215) |
| recebimento do pagamento (`tpOperGov` 2): nota referenciada, e só IBS e CBS | B34-10 (1140), B25-80 (1001) |
| ICMS previsto (`tpOperGov` 4) | NB01-10/20 (1280), NB01-30 (1281) |

O tamanho da chave (BB05-60, 1203) é do esquema do pedido. Ficam com o autorizador, por dependerem da base dele: nota
anterior inexistente ou cancelada (1214) e `tpOperGov` dela (1216 e 1217); e a chave igual à da própria nota (BB05-150,
1212), que só existe depois da numeração.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date

from app.contrato_v2.regras_rtc import Etapa
from app.core.catalogo_erros import CodigoErro
from app.core.ufs import UfDesconhecida, sigla_de
from app.dfe_servicos.leiaute import CompraGovIn
from app.nfe.base import SERIES_EMITENTE_CNPJ
from app.nfe.totais import caminho
from notasbr.cadastros import cnpj_valido, cpf_valido, mesma_raiz
from notasbr.chave import chave_valida, cnpj_da_chave, modelo_da_chave

NT = "NT 2025.002-RTC v1.61"
NT_ICMS_PREVISTO = "NT 2026.008 v1.02"
#: NB01-30, observações 1 e 2.
ICMS_PREVISTO_EXIGIDO = Etapa("NB01-30", homologacao=date(2027, 2, 1), producao=date(2027, 3, 1))
#: B25-80: grupos que a nota de recebimento do pagamento não leva.
FORA_DO_RECEBIMENTO = (
    "ICMS",
    "ISSQN",
    "IPI",
    "II",
    "PIS",
    "PISST",
    "COFINS",
    "COFINSST",
    "ICMSUFDest",
)
#: BB05-160.
TIPOS_DE_EMISSAO = frozenset("12345679")
#: BB05-110: séries com CNPJ e com CPF na chave.
SERIES_CNPJ = range(0, 910)
SERIES_CPF = range(910, 970)

Registrar = Callable[..., None]


def _regra(
    registrar: Registrar,
    regra: str,
    rejeicao: str,
    *,
    tag: str,
    esperado: object,
    recebido: object,
    nt: str = NT,
    **onde: object,
) -> None:
    registrar(
        CodigoErro.REGRA_LEIAUTE,
        **onde,
        tag=tag,
        regra=f"{nt}, {regra} (rejeição {rejeicao})",
        esperado=esperado,
        recebido=recebido,
    )


def recusar_na_nfce(registrar: Registrar) -> None:
    """BB01-10: a NFC-e não tem compra governamental."""
    _regra(
        registrar,
        "BB01-10",
        "1006",
        tag="gCompraGov",
        esperado="ausente: a compra governamental é da NF-e, modelo 55",
        recebido="informado",
    )


def _quantidade(registrar: Registrar, operacao: str, quantas: int) -> None:
    """BB05-10 a BB05-50: quantos documentos anteriores cada tipo de operação leva."""
    regra: tuple[str, str, str] | None = None
    if operacao == "1" and quantas:
        regra = ("BB05-10", "1195", "ausente no fornecimento com pagamento posterior")
    elif operacao == "2" and not quantas:
        regra = ("BB05-20", "1196", "a nota do fornecimento já realizado")
    elif operacao == "2" and quantas > 1:
        regra = ("BB05-30", "1197", "uma só chave no recebimento do pagamento")
    elif operacao == "3" and not quantas:
        regra = ("BB05-40", "1198", "a nota do pagamento já realizado")
    elif operacao == "4" and quantas:
        regra = ("BB05-50", "1199", "ausente no recebimento com fornecimento posterior")
    if regra is not None:
        numero, rejeicao, esperado = regra
        _regra(
            registrar,
            numero,
            rejeicao,
            tag="gCompraGov/refDFeAnt",
            esperado=esperado,
            recebido=quantas,
        )


def _cpf_na_chave(chave: str) -> bool | None:
    """BB05-110: se a chave leva CPF; `None` para série que a regra não cita. Na NFF (`tpEmis` 3) quem diz é o quinto
    dígito do número da nota."""
    if chave[34] == "3":
        return {"1": False, "2": True}.get(chave[29])
    serie = int(chave[22:25])
    if serie in SERIES_CPF:
        return True
    return False if serie in SERIES_CNPJ else None


def _uf_existe(codigo: str) -> bool:
    try:
        sigla_de(codigo)
    except UfDesconhecida:
        return False
    return True


def _chave(registrar: Registrar, indice: int, chave: str, *, emitente: str, ano_atual: int) -> None:
    def recusar(regra: str, rejeicao: str, esperado: object, recebido: object) -> None:
        _regra(
            registrar,
            regra,
            rejeicao,
            tag=f"gCompraGov/refDFeAnt[{indice}]",
            esperado=esperado,
            recebido=recebido,
        )

    if not chave_valida(chave):
        recusar("BB05-70", "1204", "chave com dígito verificador válido", chave[43])
    if not _uf_existe(chave[:2]):
        recusar("BB05-80", "1205", "código de UF do IBGE", chave[:2])
    ano, mes = int(chave[2:4]), int(chave[4:6])
    if not 6 <= ano <= ano_atual % 100:
        recusar("BB05-90", "1206", f"ano de 06 a {ano_atual % 100:02d}", chave[2:4])
    if not 1 <= mes <= 12:
        recusar("BB05-100", "1207", "mês de 01 a 12", chave[4:6])
    documento = cnpj_da_chave(chave)
    com_cpf = _cpf_na_chave(chave)
    if com_cpf is not None and not (
        documento.startswith("000") and cpf_valido(documento[3:])
        if com_cpf
        else cnpj_valido(documento)
    ):
        recusar("BB05-110", "1208", f"{'CPF' if com_cpf else 'CNPJ'} válido na chave", documento)
    if modelo_da_chave(chave) != "55":
        recusar("BB05-120", "1209", "55", modelo_da_chave(chave))
    if int(chave[25:34]) == 0:
        recusar("BB05-130", "1210", "número maior que zero", chave[25:34])
    if chave[2:6] > "1104" and chave[34] not in TIPOS_DE_EMISSAO:
        recusar("BB05-160", "1213", sorted(TIPOS_DE_EMISSAO), chave[34])
    # Observação da BB05-180: na nota avulsa a chave leva o CNPJ da SEFAZ, e quem sabe o emitente é o autorizador.
    avulsa_da_sefaz = int(chave[22:25]) in range(SERIES_EMITENTE_CNPJ.stop, 900)
    if not avulsa_da_sefaz and not (
        documento == emitente if com_cpf else mesma_raiz(documento, emitente)
    ):
        recusar("BB05-180", "1215", "nota do mesmo CNPJ-base ou CPF do emitente", documento)


def conferir(
    registrar: Registrar,
    compra: CompraGovIn,
    *,
    emitente: str,
    emissao: date,
    nfref: Sequence[Mapping[str, object]],
) -> None:
    """O grupo do cabeçalho da NF-e. `emitente`: CNPJ, ou CPF com zeros à esquerda, como na chave de acesso."""
    chaves = compra.refDFeAnt or []
    _quantidade(registrar, compra.tpOperGov, len(chaves))
    for indice, chave in enumerate(chaves, start=1):
        _chave(registrar, indice, chave, emitente=emitente, ano_atual=emissao.year)
        if chave in chaves[: indice - 1]:
            _regra(
                registrar,
                "BB05-140",
                "1211",
                tag=f"gCompraGov/refDFeAnt[{indice}]",
                esperado="cada chave uma só vez",
                recebido=chave,
            )
    if compra.tpOperGov == "2" and not any("refNFe" in ref for ref in nfref):
        _regra(
            registrar,
            "B34-10",
            "1140",
            tag="NFref/refNFe",
            esperado="a nota do fornecimento",
            recebido=None,
        )


def _icms_previsto(
    registrar: Registrar,
    item: int,
    *,
    informado: bool,
    modelo: str,
    operacao: str | None,
    exigido: bool,
) -> None:
    if informado == (operacao == "4") or not (informado or exigido):
        return
    regra, rejeicao, esperado = (
        ("NB01-30", "1281", "informado no recebimento com fornecimento posterior")
        if not informado
        else ("NB01-10", "1280", "ausente na NFC-e")
        if modelo == "65"
        else ("NB01-20", "1280", "só com gCompraGov/tpOperGov 4")
    )
    _regra(
        registrar,
        regra,
        rejeicao,
        nt=NT_ICMS_PREVISTO,
        item=item,
        tag="ICMS/ICMSPrevistoPagtoAntecip",
        esperado=esperado,
        recebido="informado" if informado else None,
    )


def conferir_impostos(
    registrar: Registrar,
    det: Sequence[Mapping[str, object]],
    *,
    modelo: str,
    operacao: str | None,
    emissao: date,
    ambiente: str,
) -> None:
    """Os grupos de imposto de cada item pelo `tpOperGov` (`None`: nota sem compra governamental)."""
    exigido = ICMS_PREVISTO_EXIGIDO.vigente(emissao, ambiente)
    for n, item in enumerate(det, start=1):
        _icms_previsto(
            registrar,
            n,
            informado=caminho(item, "imposto", "ICMS", "ICMSPrevistoPagtoAntecip") is not None,
            modelo=modelo,
            operacao=operacao,
            exigido=exigido,
        )
        if operacao != "2":
            continue
        informados = [t for t in FORA_DO_RECEBIMENTO if caminho(item, "imposto", t) is not None]
        if "impostoDevol" in item:
            informados.append("impostoDevol")
        for tag in informados:
            _regra(
                registrar,
                "B25-80",
                "1001",
                item=n,
                tag=tag,
                esperado="ausente: a nota de recebimento do pagamento leva só IBS e CBS",
                recebido="informado",
            )


__all__ = ["conferir", "conferir_impostos", "recusar_na_nfce"]
