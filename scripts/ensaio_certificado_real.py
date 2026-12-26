"""Ensaio local com o certificado A1 **real** do dono — **sem transmitir nada**.

Para quem é: o dono, no próprio computador. O agente não roda este script com certificado real, porque
digitar a senha de um certificado ICP-Brasil é ato do titular.

O que faz, na ordem do serviço real do contrato v2:

1. pede a senha na tela (`getpass`: não aparece, não vai para histórico, não é gravada);
2. abre o PFX em memória e lê CNPJ, validade e impressão digital;
3. monta uma NF-e de **teste** do contrato v2 (tributos prontos, `tpAmb=2` = homologação), com o CNPJ do
   certificado como emitente e dados fictícios no resto;
4. assina com o certificado real e valida no XSD oficial do leiaute 4.00;
5. grava um relatório JSON **sem segredo** (sem senha, sem chave privada, sem o XML) e diz PASS ou FAIL.

O que **não** faz: não abre conexão de rede, não chama SEFAZ, não grava o PFX nem a senha em lugar nenhum.
O XML assinado fica só em memória; com `--salvar-xml` ele é gravado no caminho pedido, para inspeção.

Uso::

    python -m scripts.ensaio_certificado_real --pfx "C:/caminho/certificado.pfx"
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.contrato_v2 import prova as provas
from app.contrato_v2.pedido import PedidoV2In, converter
from app.nfe.assinatura import assinar_nfe
from app.nfe.gerador import gerar_nfe
from app.nfe.pedido import _extrair_chave, montar_nota
from app.nfe.validacao import ErroValidacaoNFe, validar_xsd

#: Destinatário fictício com CPF de teste válido (dígitos verificadores corretos, não é pessoa real).
DESTINATARIO = {
    "documento": "11144477735",
    "nome": "NF-E EMITIDA EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL",
    "logradouro": "Rua de Teste",
    "numero": "1",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000",
    "indIEDest": "9",
}


def pedido_de_teste(cnpj: str) -> dict:
    """NF-e de R$ 100,00 com ICMS 17%, PIS e COFINS — números conferidos como o DZ23 manda."""
    item = {
        "cProd": "ENSAIO",
        "xProd": "ITEM DE ENSAIO LOCAL - SEM VALOR FISCAL",
        "NCM": "22030000",
        "CFOP": "5102",
        "indTot": "1",
        "uCom": "UN",
        "qCom_dec": "1",
        "vUnCom_cents": 10000,
        "vProd_cents": 10000,
        "ICMS": {
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 10000,
            "pICMS_ppm": 170000,
            "vICMS_cents": 1700,
        },
        "PIS": {"CST": "01", "vBC_cents": 10000, "pPIS_ppm": 16500, "vPIS_cents": 165},
        "COFINS": {"CST": "01", "vBC_cents": 10000, "pCOFINS_ppm": 76000, "vCOFINS_cents": 760},
    }
    return {
        "referencia": "ENSAIOLOCAL" + "0" * 21,
        "ambiente": "homologacao",
        "calculo": {
            "id": "ensaio",
            "motor": "ensaio-local",
            "arredondamento": "nbr5891-half-even-v1",
        },
        "emitente": {
            "cnpj": cnpj,
            "nome": "EMITENTE DO ENSAIO LOCAL",
            "ie": "1234567890",
            "crt": "3",
            "logradouro": "Rua de Teste",
            "numero": "1",
            "bairro": "Centro",
            "municipio": "Goiania",
            "codigo_municipio": "5208707",
            "uf": "GO",
            "cep": "74000000",
        },
        "natOp": "VENDA DE MERCADORIA",
        "tpNF": "1",
        "finNFe": "1",
        "indFinal": "1",
        "indPres": "1",
        "transp": {"modFrete": "9"},
        "pag": {"detPag": [{"tPag": "01", "vPag_cents": 10000}]},
        "destinatario": DESTINATARIO,
        "itens": [item],
        "total": {
            "vBC_cents": 10000,
            "vICMS_cents": 1700,
            "vProd_cents": 10000,
            "vDesc_cents": 0,
            "vPIS_cents": 165,
            "vCOFINS_cents": 760,
            "vNF_cents": 10000,
        },
    }


def ensaiar(pfx: bytes, senha: str) -> tuple[dict, bytes | None]:
    """Devolve `(relatorio, xml_assinado)`. O relatório nunca carrega segredo."""
    relatorio: dict = {
        "quando": datetime.now(UTC).isoformat(timespec="seconds"),
        "transmitido": False,
        "rede": "nenhuma",
    }
    try:
        certificado = CertificadoA1.de_pfx(pfx, senha)
    except ErroCertificado as exc:
        relatorio.update(resultado="FAIL", etapa="abrir_pfx", motivo=str(exc))
        return relatorio, None
    relatorio["certificado"] = {
        "cnpj": certificado.cnpj,
        "valido_ate": certificado.valido_ate.isoformat(),
        "expirado": certificado.expirado,
        "fingerprint_sha256": certificado.fingerprint_sha256,
    }
    if not certificado.cnpj:
        relatorio.update(
            resultado="FAIL",
            etapa="cnpj",
            motivo="certificado sem CNPJ (e-CPF): a NF-e de pessoa jurídica é assinada com e-CNPJ",
        )
        return relatorio, None

    convertido = converter(
        PedidoV2In.model_validate(pedido_de_teste(certificado.cnpj)), modelo_codigo="55"
    )
    # 889: a última série do emitente CNPJ com aplicativo próprio (NT 2018.001 v1.10, 3.2); não colide com série em uso.
    nota = montar_nota(convertido.pedido, numero=1, serie=889)
    nota.ambiente = "2"
    assinado = assinar_nfe(gerar_nfe(nota), certificado)
    try:
        validar_xsd(assinado)
    except ErroValidacaoNFe as exc:
        relatorio.update(resultado="FAIL", etapa="xsd", motivo=str(exc)[:500])
        return relatorio, assinado
    chave = _extrair_chave(assinado)
    relatorio.update(
        resultado="PASS",
        chave=chave,
        chave_valida=provas.chave_valida(chave, "55"),
        assinatura="PASS",
        xsd="PASS",
        observacao=(
            "XML assinado com o certificado real e aceito pelo XSD oficial 4.00. Nada foi enviado: "
            "a prova de homologação (protocolo da SEFAZ) exige credenciamento e envio, que este ensaio "
            "não faz."
        ),
    )
    return relatorio, assinado


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pfx", required=True, type=Path, help="caminho do arquivo .pfx/.p12")
    parser.add_argument(
        "--relatorio", type=Path, default=Path("ensaio-certificado.json"), help="saída JSON"
    )
    parser.add_argument("--salvar-xml", type=Path, default=None, help="grava o XML assinado")
    args = parser.parse_args(argv)

    senha = getpass.getpass("Senha do certificado (não aparece na tela): ")
    relatorio, xml = ensaiar(args.pfx.read_bytes(), senha)
    del senha
    args.relatorio.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2), encoding="utf-8")
    if xml is not None and args.salvar_xml is not None:
        args.salvar_xml.write_bytes(xml)
    print(f"{relatorio['resultado']}: relatório em {args.relatorio}")
    return 0 if relatorio["resultado"] == "PASS" else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
