"""DAMDFE — representação impressa do MDF-e, a partir do XML autorizado.

Fonte do leiaute: MOC MDF-e 3.00b, Anexo II (`sources/oficiais/insumos-2026-12-03/mdfe/manuais/`
`MDFe-Anexo-II-Especif-DAMDFE.pdf` e `MOC-MDFe-Anexo-II-DAMDFE-v3.00b.docx`), figura 2.7.1 (modal rodoviário,
emissão normal). Os caminhos do XML são os do `mdfe_v3.00.xsd` e do `mdfeModalRodoviario_v3.00.xsd`
(`src/notasbr/schemas/mdfe-3.00/`).

Campos da figura 2.7.1, e de onde cada um sai:

1. Emitente: `emit/xNome`, endereço (`enderEmit`), município/UF, CEP, CNPJ, IE e RNTRC (`rodo/infANTT/RNTRC`)
2. Modelo, série, número, FL n/N, data e hora de emissão, UF de carregamento e de descarregamento (`ide`)
3. Qtd. CT-e, Qtd. NF-e e peso total (`tot`)
4. Protocolo de autorização, chave de acesso com código de barras CODE-128C e consulta (QR Code de
   `infMDFeSupl/qrCodMDFe`, item 2.3)
5. Veículo: placa e RNTRC de cada veículo — tração e reboques; o RNTRC é o do proprietário (`prop/RNTRC`) quando o
   veículo é de terceiro, senão o do emitente
6. Condutor: CPF e nome
7. Vale-pedágio: responsável (`disp/CNPJPg` ou `CPFPg`), fornecedor (`CNPJForn`) e número do comprovante (`nCompra`)
8. Observações (`infAdic/infCpl`)
9. Composição da carga: chaves dos CT-e e NF-e vinculados, com as unidades de transporte e de carga de cada um

O item 2.1 permite campos além do padrão, abaixo dele: o motor imprime também modal, tipo de transportador
(`ide/tpTransp`), percurso, tara, capacidades e valor da carga. **Seguro (`seg`) e produto predominante (`prodPred`)
não aparecem na figura 2.7.1 e não são impressos** — o anexo não os prevê. O desenho está em `app.danfe.mdfe_desenho`.

O que falta no XML é impresso como ausente, nunca suposto.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.danfe.avisos_do_impresso import registrar_ausentes
from app.danfe.comum import data_hora_completa
from app.danfe.formatos import cep as formatar_cep
from app.danfe.formatos import moeda
from app.danfe.mdfe_desenho import desenhar_damdfe
from app.danfe.mdfe_modais import (
    UNIDADES_DE_CARGA,
    UNIDADES_DE_TRANSPORTE,
    DadosDoModal,
    dados_do_modal,
    data_e_hora,
    procurar,
)
from notasbr.cadastros import formatar_documento
from notasbr.xml_util import local, parse_seguro


@dataclass(slots=True)
class DadosDamdfe:
    chave: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    numero: str = ""
    serie: str = ""
    modelo: str = ""
    emissao: str = ""
    ambiente: str = ""
    tipo_emissao: str = ""
    tipo_transportador: str = ""
    modal: str = ""

    emitente_nome: str = ""
    emitente_documento: str = ""
    emitente_ie: str = ""
    emitente_endereco: str = ""
    emitente_municipio_uf: str = ""
    emitente_cep: str = ""

    uf_inicio: str = ""
    uf_fim: str = ""
    municipios_carregamento: list[str] = field(default_factory=list)
    municipios_descarga: list[str] = field(default_factory=list)
    ufs_percurso: list[str] = field(default_factory=list)

    rntrc: str = ""
    placa: str = ""
    rntrc_tracao: str = ""
    #: (placa, RNTRC) de cada reboque, na ordem do XML.
    reboques: list[tuple[str, str]] = field(default_factory=list)
    #: (responsável, fornecedor, número do comprovante) de cada dispositivo de vale-pedágio.
    vale_pedagio: list[tuple[str, str, str]] = field(default_factory=list)
    tara: str = ""
    capacidade_kg: str = ""
    capacidade_m3: str = ""
    condutores: list[tuple[str, str]] = field(default_factory=list)

    chaves_cte: list[str] = field(default_factory=list)
    chaves_nfe: list[str] = field(default_factory=list)
    #: Por chave vinculada: identificação das unidades de transporte e de carga dela.
    unidades_transporte: dict[str, list[str]] = field(default_factory=dict)
    unidades_carga: dict[str, list[str]] = field(default_factory=dict)
    qr_code: str = ""
    quantidade_cte: str = ""
    quantidade_nfe: str = ""
    valor_carga: str = ""
    unidade_carga: str = ""
    quantidade_carga: str = ""

    informacoes_adicionais: str = ""
    informacoes_fisco: str = ""
    quantidade_mdfe: str = ""
    chaves_mdfe: list[str] = field(default_factory=list)
    #: `ide/modal` e os quadros dos modais aéreo, aquaviário e ferroviário.
    codigo_modal: str = ""
    dados_modal: DadosDoModal | None = None
    ausentes: list[str] = field(default_factory=list)


MODAIS = {
    "1": "1-Rodoviário",
    "2": "2-Aéreo",
    "3": "3-Aquaviário",
    "4": "4-Ferroviário",
}

UNIDADES_CARGA = {"01": "KG", "02": "TON"}

#: `tpTransp` (`TTransp`): 1 ETC, 2 TAC, 3 CTC.
TRANSPORTADORES = {"1": "1-ETC", "2": "2-TAC", "3": "3-CTC"}

VEICULO = "MDFe/infMDFe/infModal/rodo/veicTracao"


def _documento(valor: str) -> str:
    return formatar_documento(valor)


def _unidades(dados: DadosDamdfe, chave: str, documento) -> None:
    """Unidades de transporte e de carga do documento vinculado, cada uma com o tipo e a identificação."""
    for elemento in documento.iter():
        nome = local(elemento.tag)
        for grupo, sufixo, tipos, destino in (
            ("infUnidTransp", "UnidTransp", UNIDADES_DE_TRANSPORTE, dados.unidades_transporte),
            ("infUnidCarga", "UnidCarga", UNIDADES_DE_CARGA, dados.unidades_carga),
        ):
            if nome == grupo:
                tipo = procurar(elemento, f"tp{sufixo}")
                unidade = (tipos.get(tipo, tipo), procurar(elemento, f"id{sufixo}"))
                destino.setdefault(chave, []).append(" ".join(filter(None, unidade)))


def extrair_damdfe(xml: bytes | str) -> DadosDamdfe:
    """Extrai os campos do DAMDFE do XML autorizado do MDF-e."""
    dados = xml.encode("utf-8") if isinstance(xml, str) else xml
    raiz = parse_seguro(dados)

    chave = ""
    for elemento in raiz.iter():
        if local(elemento.tag) == "infMDFe":
            identificador = elemento.get("Id") or ""
            chave = identificador[4:] if identificador.startswith("MDFe") else identificador
            break

    # O leiaute 3.00 chama a modalidade de `ide/modal` (`TModalMD`); `modTransp` é do CT-e e nunca vem no MDF-e.
    modal = procurar(raiz, "MDFe/infMDFe/ide/modal")
    transportador = procurar(raiz, "MDFe/infMDFe/ide/tpTransp")
    rntrc_emitente = procurar(raiz, "MDFe/infMDFe/infModal/rodo/infANTT/RNTRC")
    unidade = procurar(raiz, "MDFe/infMDFe/tot/cUnid")

    dados_mdfe = DadosDamdfe(
        chave=chave,
        protocolo=procurar(raiz, "protMDFe/infProt/nProt"),
        status=procurar(raiz, "protMDFe/infProt/cStat"),
        data_autorizacao=data_hora_completa(procurar(raiz, "protMDFe/infProt/dhRecbto")),
        numero=procurar(raiz, "MDFe/infMDFe/ide/nMDF"),
        serie=procurar(raiz, "MDFe/infMDFe/ide/serie"),
        modelo=procurar(raiz, "MDFe/infMDFe/ide/mod"),
        emissao=data_e_hora(procurar(raiz, "MDFe/infMDFe/ide/dhEmi")),
        ambiente=procurar(raiz, "MDFe/infMDFe/ide/tpAmb"),
        tipo_emissao=procurar(raiz, "MDFe/infMDFe/ide/tpEmis"),
        tipo_transportador=TRANSPORTADORES.get(transportador, transportador),
        modal=MODAIS.get(modal, modal),
        emitente_nome=procurar(raiz, "MDFe/infMDFe/emit/xNome"),
        emitente_documento=_documento(
            procurar(raiz, "MDFe/infMDFe/emit/CNPJ") or procurar(raiz, "MDFe/infMDFe/emit/CPF")
        ),
        emitente_ie=procurar(raiz, "MDFe/infMDFe/emit/IE"),
        emitente_endereco=", ".join(
            filter(
                None,
                [
                    procurar(raiz, "MDFe/infMDFe/emit/enderEmit/xLgr"),
                    procurar(raiz, "MDFe/infMDFe/emit/enderEmit/nro"),
                    procurar(raiz, "MDFe/infMDFe/emit/enderEmit/xCpl"),
                    procurar(raiz, "MDFe/infMDFe/emit/enderEmit/xBairro"),
                ],
            )
        ),
        emitente_municipio_uf=" / ".join(
            filter(
                None,
                [
                    procurar(raiz, "MDFe/infMDFe/emit/enderEmit/xMun"),
                    procurar(raiz, "MDFe/infMDFe/emit/enderEmit/UF"),
                ],
            )
        ),
        emitente_cep=formatar_cep(procurar(raiz, "MDFe/infMDFe/emit/enderEmit/CEP")),
        uf_inicio=procurar(raiz, "MDFe/infMDFe/ide/UFIni"),
        uf_fim=procurar(raiz, "MDFe/infMDFe/ide/UFFim"),
        # No leiaute 3.00b o veículo de tração fica em `rodo/veicTracao`; o caminho antigo, direto
        # em `rodo`, é mantido porque o construtor de teste legado e emissores antigos o usam.
        rntrc=rntrc_emitente,
        rntrc_tracao=procurar(raiz, f"{VEICULO}/prop/RNTRC") or rntrc_emitente,
        qr_code=procurar(raiz, "MDFe/infMDFeSupl/qrCodMDFe", "infMDFeSupl/qrCodMDFe"),
        placa=procurar(raiz, f"{VEICULO}/placa", "MDFe/infMDFe/infModal/rodo/placa"),
        tara=procurar(raiz, f"{VEICULO}/tara", "MDFe/infMDFe/infModal/rodo/tara"),
        capacidade_kg=procurar(raiz, f"{VEICULO}/capKG", "MDFe/infMDFe/infModal/rodo/capKG"),
        capacidade_m3=procurar(raiz, f"{VEICULO}/capM3", "MDFe/infMDFe/infModal/rodo/capM3"),
        quantidade_cte=procurar(raiz, "MDFe/infMDFe/tot/qCTe"),
        quantidade_nfe=procurar(raiz, "MDFe/infMDFe/tot/qNFe"),
        valor_carga=moeda(procurar(raiz, "MDFe/infMDFe/tot/vCarga")),
        unidade_carga=UNIDADES_CARGA.get(unidade, unidade),
        quantidade_carga=procurar(raiz, "MDFe/infMDFe/tot/qCarga"),
        informacoes_adicionais=procurar(raiz, "MDFe/infMDFe/infAdic/infCpl"),
        informacoes_fisco=procurar(raiz, "MDFe/infMDFe/infAdic/infAdFisco"),
        quantidade_mdfe=procurar(raiz, "MDFe/infMDFe/tot/qMDFe"),
        codigo_modal=modal,
        dados_modal=dados_do_modal(raiz),
    )

    # Municípios de carregamento e descarga, UFs de percurso e chaves de CT-e.
    # A ordem do documento é preservada: é a ordem de conferência da rota.
    for elemento in raiz.iter():
        tag = local(elemento.tag)
        if tag == "infMunCarrega":
            nome = procurar(elemento, "xMunCarrega")
            if nome:
                dados_mdfe.municipios_carregamento.append(nome)
        elif tag == "infMunDescarga":
            nome = procurar(elemento, "xMunDescarga")
            if nome:
                dados_mdfe.municipios_descarga.append(nome)
        elif tag == "infPercurso":
            # `infPercurso/UFPer` (mdfeTiposBasico_v3.00.xsd).
            uf = procurar(elemento, "UFPer")
            if uf:
                dados_mdfe.ufs_percurso.append(uf)
        elif tag in ("infCTe", "infNFe"):
            chave_do_documento = procurar(elemento, "chCTe" if tag == "infCTe" else "chNFe")
            if chave_do_documento:
                vinculados = dados_mdfe.chaves_cte if tag == "infCTe" else dados_mdfe.chaves_nfe
                vinculados.append(chave_do_documento)
                _unidades(dados_mdfe, chave_do_documento, elemento)
        elif tag == "infMDFeTransp":
            referido = procurar(elemento, "chMDFe")
            if referido:
                dados_mdfe.chaves_mdfe.append(referido)
                _unidades(dados_mdfe, referido, elemento)
        elif tag == "veicReboque":
            placa_reboque = procurar(elemento, "placa")
            if placa_reboque:
                dados_mdfe.reboques.append(
                    (placa_reboque, procurar(elemento, "prop/RNTRC") or rntrc_emitente)
                )
        elif tag == "disp":
            fornecedor = procurar(elemento, "CNPJForn")
            if fornecedor:
                responsavel = procurar(elemento, "CNPJPg") or procurar(elemento, "CPFPg")
                dados_mdfe.vale_pedagio.append(
                    (
                        _documento(responsavel),
                        _documento(fornecedor),
                        procurar(elemento, "nCompra"),
                    )
                )
        elif tag == "condutor":
            nome_condutor = procurar(elemento, "xNome")
            if nome_condutor:
                dados_mdfe.condutores.append((nome_condutor, _documento(procurar(elemento, "CPF"))))

    obrigatorios = {
        "chave": dados_mdfe.chave,
        "numero": dados_mdfe.numero,
        "emitente_nome": dados_mdfe.emitente_nome,
        "uf_inicio": dados_mdfe.uf_inicio,
        "valor_carga": dados_mdfe.valor_carga,
        "protocolo": dados_mdfe.protocolo,
        "qr_code": dados_mdfe.qr_code,
    }
    dados_mdfe.ausentes = [campo for campo, valor in obrigatorios.items() if not valor]
    return dados_mdfe


def gerar_damdfe(dados: DadosDamdfe) -> bytes:
    """Gera o DAMDFE em PDF (A4 retrato), com quantas folhas forem necessárias."""
    registrar_ausentes(dados.ausentes)
    return desenhar_damdfe(dados)
