"""Resolve UF -> autorizador -> URL 4.00 a partir do ACBrNFeServicos.ini.

O arquivo tem uma indireção explícita: o bloco da UF pode dizer `Usar=NFe_SVRS_P`. Seguir
essa cadeia é usar o dado da própria fonte — diferente de deduzir "AC fica com SVRS" por
semelhança.

Duas armadilhas tratadas aqui:

- **`?wsdl` não é endpoint.** Muitas linhas trazem a URL do WSDL. Enviar SOAP para o WSDL
  devolve erro de contrato, não de dados. O sufixo é removido e o endpoint fica correto.
- **Chave do serviço é case-insensitive na prática** (`NFeAutorizacao_4.00` e
  `NfeAutorizacao_4.00` coexistem). Normalizar para minúsculas antes de procurar — comparar
  case-sensitive achou só 10 das 27 UFs.

Uso:
    python -m scripts.converter_acbr_nfe            # gera data/endpoints_nfe_acbr.json
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from app.catalogo import UFS, validar_lote

INI = Path("data/fontes/ACBrNFeServicos.ini")
FONTE = "https://svn.code.sf.net/p/acbr/code/trunk2/Fontes/ACBrDFe/ACBrNFe/ACBrNFeServicos.ini"
SAIDA = Path("data/endpoints_nfe_acbr.json")
#: Linhas de CT-e/CT-e OS da página oficial da SVRS (`scripts.extrair_servicos_cte_svrs`).
OFICIAL_CTE = Path("data/endpoints_cte_oficial.json")
MODELOS_CTE = frozenset({"57", "67"})
#: Linhas de MDF-e da página oficial da SVRS (`scripts.extrair_servicos_svrs`, documento `mdfe`): as 27 UFs, pelo
#: MOC MDF-e 3.00b §3.9 (a SEFAZ Virtual RS autoriza para todos os Estados).
OFICIAL_MDFE = Path("data/endpoints_mdfe_oficial.json")
MODELOS_MDFE = frozenset({"58"})
#: Linhas da NF-e (55) das páginas oficiais "Relação de Serviços Web" (`scripts.extrair_webservices_nfe`): as 27 UF,
#: seis serviços, produção e homologação. A cobertura é por chave (UF, modelo, ambiente, serviço), não por UF: a
#: fonte oficial só vale onde fala do serviço. NFC-e (65) fica de fora: a página lida não cobre esse modelo.
OFICIAL_NFE = Path("data/endpoints_nfe_oficial.json")
#: Serviços do CT-e extraídos da página oficial (URLs de QR Code por autorizador e ambiente).
SERVICOS_CTE_OFICIAL = Path("data/cte_servicos_svrs.json")
#: UF x ambiente -> URL de consulta do QR Code do CT-e (lida por `app.cte.qrcode`).
SAIDA_QRCODE = Path("data/cte_qrcode_uf.json")

#: Chave no INI (minúscula) -> serviço do nosso enum.
FONTE_CTE = "https://svn.code.sf.net/p/acbr/code/trunk2/Fontes/ACBrDFe/ACBrCTe/ACBrCTeServicos.ini"
FONTE_MDFE = (
    "https://svn.code.sf.net/p/acbr/code/trunk2/Fontes/ACBrDFe/ACBrMDFe/ACBrMDFeServicos.ini"
)

MAPA_CTE = {
    "cterecepcaosinc_3.00": "CTeRecepcaoSinc",
    "cterecepcaosinc_4.00": "CTeRecepcaoSinc",
    "cterecepcaoevento_3.00": "CTeRecepcaoEvento",
    "cterecepcaoevento_4.00": "CTeRecepcaoEvento",
    # O INI do ACBr grafa a chave do evento SEM o prefixo do documento nas seções
    # compartilhadas (`RecepcaoEvento_3.00`). Sem estas linhas, só a recepção síncrona
    # entrava no catálogo e o CT-e ficava com 1 de 7 serviços (auditoria §30).
    "recepcaoevento_3.00": "CTeRecepcaoEvento",
    "recepcaoevento_4.00": "CTeRecepcaoEvento",
    "ctestatusservico_3.00": "CTeStatusServico",
    "ctestatusservico_4.00": "CTeStatusServico",
    # Consulta por chave (`CTeConsultaV4`): só a 4.00, a do leiaute implementado.
    "cteconsultaprotocolo_4.00": "CTeConsultaV4",
    # Recepção do CT-e Simplificado (modelo 57, NT CT-e 2024.002 v1.05 §2, `CTeRecepcaoSimpV4`).
    "cterecepcaosimp_4.00": "CTeRecepcaoSimp",
}
#: CT-e OS (modelo 67): mesmo INI e mesmos blocos por UF do CT-e. A recepção é própria (`CTeRecepcaoOSV4`,
#: MOC CT-e 4.00 §4.3); status e evento são os mesmos serviços do CT-e, repetidos com `modelo='67'` porque a
#: tabela separa endpoint por modelo. Só a versão 4.00: o leiaute implementado é o 4.00.
MAPA_CTE_OS = {
    "cterecepcaoos_4.00": "CTeRecepcaoOS",
    "recepcaoevento_4.00": "CTeRecepcaoEvento",
    "cterecepcaoevento_4.00": "CTeRecepcaoEvento",
    "ctestatusservico_4.00": "CTeStatusServico",
    "cteconsultaprotocolo_4.00": "CTeConsultaV4",
}
MAPA_MDFE = {
    "mdferecepcaosinc_3.00": "MDFeRecepcaoSinc",
    "mdferecepcaoevento_3.00": "MDFeRecepcaoEvento",
    # Mesma indireção do CT-e: a chave do evento aparece sem o prefixo do documento.
    "recepcaoevento_1.00": "MDFeRecepcaoEvento",
    "recepcaoevento_3.00": "MDFeRecepcaoEvento",
    "mdfestatusservico_1.00": "MDFeStatusServico",
    "mdfestatusservico_3.00": "MDFeStatusServico",
}

MAPA = {
    "nfeautorizacao_4.00": "NFeAutorizacao",
    "nferetautorizacao_4.00": "NFeRetAutorizacao",
    "nfestatusservico_4.00": "NFeStatusServico",
    "nfeconsultaprotocolo_4.00": "NFeConsultaProtocolo",
    "nfeinutilizacao_4.00": "NFeInutilizacao",
    # Chave do evento no INI (NF-e e NFC-e). Estava grafada `recepcacevento`/`recepaoevento`, e o ACBr ficava sem
    # nenhum NFeRecepcaoEvento. Onde a fonte oficial cobre a chave, vale ela (`sem_linhas_oficiais`).
    "recepcaoevento_4.00": "NFeRecepcaoEvento",
}


def ler_secoes(caminho: Path | None = None) -> dict[str, dict[str, str]]:
    texto = (caminho or INI).read_text(encoding="latin-1")
    secoes: dict[str, dict[str, str]] = {}
    for achado in re.finditer(r"^\[([^\]]+)\](.*?)(?=^\[|\Z)", texto, flags=re.M | re.S):
        nome, corpo = achado.group(1).strip(), achado.group(2)
        kv: dict[str, str] = {}
        for linha in corpo.splitlines():
            if "=" in linha and not linha.strip().startswith(";"):
                chave, valor = linha.split("=", 1)
                kv[chave.strip().lower()] = valor.strip()
        secoes[nome] = kv
    return secoes


def _ufs_do_arquivo(caminho: Path) -> frozenset[str]:
    if not caminho.is_file():
        return frozenset()
    return frozenset(linha["uf"] for linha in json.loads(caminho.read_text(encoding="utf-8")))


def ufs_com_cte_oficial() -> frozenset[str]:
    """UFs cujos endpoints de CT-e vêm da página oficial (prevalece sobre o ACBr)."""
    return _ufs_do_arquivo(OFICIAL_CTE)


def ufs_com_mdfe_oficial() -> frozenset[str]:
    """UFs cujos endpoints de MDF-e vêm da página oficial (prevalece sobre o ACBr)."""
    return _ufs_do_arquivo(OFICIAL_MDFE)


def chaves_com_nfe_oficial() -> frozenset[tuple[str, str, str, str]]:
    """Chaves (UF, modelo, ambiente, serviço) da NF-e que as páginas oficiais cobrem (prevalecem sobre o ACBr)."""
    if not OFICIAL_NFE.is_file():
        return frozenset()
    return frozenset(
        (linha["uf"], linha["modelo"], linha["ambiente"], linha["servico"])
        for linha in json.loads(OFICIAL_NFE.read_text(encoding="utf-8"))
    )


def sem_linhas_oficiais(linhas: list[dict]) -> list[dict]:
    """Tira do catálogo de terceiro as linhas que a fonte oficial já cobre (vale a oficial).

    CT-e, CT-e OS e MDF-e: por UF (a página da SVRS cobre o documento inteiro para a UF). NF-e: por chave.
    """
    cobertas = ((MODELOS_CTE, ufs_com_cte_oficial()), (MODELOS_MDFE, ufs_com_mdfe_oficial()))
    nfe = chaves_com_nfe_oficial()
    return [
        linha
        for linha in linhas
        if not any(linha["modelo"] in modelos and linha["uf"] in ufs for modelos, ufs in cobertas)
        and (linha["uf"], linha["modelo"], linha["ambiente"], linha["servico"]) not in nfe
    ]


def resolver(secoes: dict[str, dict[str, str]], inicial: str) -> tuple[str, dict[str, str]]:
    """Segue a cadeia `Usar=` até um bloco com chaves de serviço."""
    atual = inicial
    for _ in range(4):
        bloco = secoes.get(atual)
        if bloco is None:
            return atual, {}
        if any(k in bloco for k in MAPA):
            return atual, bloco
        proximo = bloco.get("usar")
        if not proximo:
            return atual, bloco
        atual = proximo
    return atual, secoes.get(atual, {})


def limpar(url: str) -> str:
    """Remove `?wsdl`: o endpoint SOAP é a URL sem o sufixo de descrição."""
    return url.split("?")[0].strip()


def linhas_acbr() -> tuple[list[dict], Counter]:
    """Linhas do catálogo lidas dos INI do ACBr (todas as UFs), deduplicadas por versão."""
    linhas: list[dict] = []
    usados: Counter = Counter()

    # Um INI por documento, mesma estrutura e mesma indireção `Usar=`.
    # O modelo vai na linha porque os hosts divergem em algumas UFs
    # (SP: nfe.fazenda.sp x nfce.fazenda.sp).
    FONTES_POR_DOC = (
        (INI, "NFe", "55", MAPA, FONTE),
        (INI, "NFCe", "65", MAPA, FONTE),
        (Path("data/fontes/ACBrCTeServicos.ini"), "CTe", "57", MAPA_CTE, FONTE_CTE),
        (Path("data/fontes/ACBrCTeServicos.ini"), "CTe", "67", MAPA_CTE_OS, FONTE_CTE),
        (Path("data/fontes/ACBrMDFeServicos.ini"), "MDFe", "58", MAPA_MDFE, FONTE_MDFE),
    )

    for arquivo, prefixo, modelo, mapa, fonte in FONTES_POR_DOC:
        if not arquivo.is_file():
            print(f"aviso: {arquivo} ausente — pulando {prefixo}")
            continue
        secoes = ler_secoes(arquivo)
        for uf in UFS:
            for sufixo, ambiente in (("P", "1"), ("H", "2")):
                secao, bloco = resolver(secoes, f"{prefixo}_{uf}_{sufixo}")
                if not bloco:
                    continue
                autorizador = secao.split("_")[1] if "_" in secao else uf
                usados[autorizador] += 1
                for chave, servico in mapa.items():
                    url = bloco.get(chave)
                    if not url:
                        continue
                    limpa = limpar(url)
                    if not limpa.startswith("https://"):
                        continue
                    linhas.append(
                        {
                            "uf": uf,
                            "modelo": modelo,
                            "ambiente": ambiente,
                            "servico": servico,
                            "url": limpa,
                            "versao_soap": "1.2",
                            "fonte_url": fonte,
                            "autorizador": autorizador,
                        }
                    )

    # O mesmo serviço aparece em duas versões (3.00 e 4.00) e ambas caem no mesmo nome do
    # nosso enum. Ficar com as duas gera chave `(uf, modelo, ambiente, servico)` repetida.
    # Preferir a **última** ocorrência: os blocos 4.00 vêm depois dos 3.00 no arquivo.
    unicas: dict[tuple[str, str, str, str], dict] = {}
    for linha in linhas:
        unicas[(linha["uf"], linha["modelo"], linha["ambiente"], linha["servico"])] = linha
    if len(unicas) != len(linhas):
        print(f"deduplicado: {len(linhas)} -> {len(unicas)} (versões 3.00/4.00 do mesmo serviço)")
    linhas = list(unicas.values())

    return linhas, usados


def tabela_qrcode(linhas: list[dict], oficial: dict) -> dict:
    """URL de QR Code do CT-e por UF e ambiente.

    A URL é sempre a da página oficial da SVRS para o autorizador. Quem é o autorizador da UF vem da página
    quando ela afirma (MG, MS, MT, PR, SP, RS) e, nas demais, do bloco `Usar=` do INI do ACBr — procedência
    gravada em `procedencia_autorizador`. O ACBr nomeia o bloco da SEFAZ Virtual SP como "SP": a tradução para
    a sigla oficial usa a relação UF -> autorizador da própria página.
    """
    autorizadores = oficial["autorizadores"]
    uf_oficial = oficial["uf_autorizador"]
    ufs: dict[str, dict[str, dict[str, str]]] = {}
    for linha in linhas:
        if linha["modelo"] != "57":
            continue
        uf, ambiente = linha["uf"], linha["ambiente"]
        if uf in uf_oficial:
            sigla, procedencia = uf_oficial[uf], "oficial"
        else:
            bruto = linha["autorizador"]
            sigla, procedencia = uf_oficial.get(bruto, bruto), "terceiro"
        if sigla not in autorizadores:
            continue
        ufs.setdefault(uf, {})[ambiente] = {
            "autorizador": sigla,
            "procedencia_autorizador": procedencia,
            "url": autorizadores[sigla]["ambientes"][ambiente]["qrcode"],
        }
    return {
        "fonte_url": oficial["fonte"]["url"],
        "fonte_autorizador_terceiro": FONTE_CTE,
        "formato": "<url>?chCTe=<chave de 44 posições>&tpAmb=<1|2> (MOC CT-e 4.00 §9.2.1, emissão normal)",
        "ufs": {uf: dict(sorted(ambientes.items())) for uf, ambientes in sorted(ufs.items())},
    }


def main() -> int:
    if not INI.is_file():
        print(f"arquivo ausente: {INI} (baixe de {FONTE})")
        return 2

    linhas, usados = linhas_acbr()

    # NF-e (55): onde as páginas oficiais "Relação de Serviços Web" cobrem o serviço, vale a oficial
    # (`data/endpoints_nfe_oficial.json`, `scripts.extrair_webservices_nfe`).
    # CT-e (57), CT-e OS (67) e MDF-e (58): onde a página oficial da SVRS cobre a UF, vale a página oficial
    # (`data/endpoints_cte_oficial.json` e `data/endpoints_mdfe_oficial.json`, gerados por
    # `scripts.extrair_servicos_svrs`). As linhas do ACBr dessas UFs saem daqui para não haver duas procedências
    # para o mesmo endpoint.
    antes = len(linhas)
    linhas = sem_linhas_oficiais(linhas)
    print(
        f"NF-e pela fonte oficial em {len(chaves_com_nfe_oficial())} chave(s), CT-e em "
        f"{sorted(ufs_com_cte_oficial())} e MDF-e em {len(ufs_com_mdfe_oficial())} UF(s): "
        f"{antes - len(linhas)} linha(s) do ACBr removida(s)"
    )

    validas, erros = validar_lote(linhas)
    for erro in erros[:5]:
        print(f"  ERRO: {erro}")

    SAIDA.write_text(json.dumps(linhas, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if SERVICOS_CTE_OFICIAL.is_file():
        oficial = json.loads(SERVICOS_CTE_OFICIAL.read_text(encoding="utf-8"))
        qr = tabela_qrcode(linhas_acbr()[0], oficial)
        SAIDA_QRCODE.write_text(
            json.dumps(qr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"QR Code do CT-e: {len(qr['ufs'])} UF(s) -> {SAIDA_QRCODE}")
    ufs_com = len({linha["uf"] for linha in linhas})
    print(f"linhas={len(linhas)} válidas={len(validas)} erros={len(erros)} UFs={ufs_com}/27")
    print(f"autorizadores usados: {usados.most_common(6)}")
    print(f"-> {SAIDA}")
    return 1 if erros else 0


if __name__ == "__main__":
    raise SystemExit(main())
