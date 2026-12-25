"""Apoio aos testes de operação (backup/restore e observabilidade): emissão sintética e varredura de PII.

Tudo aqui é sintético: CPF, CNPJ, e-mail e certificado são de teste, e nada sai da máquina (transporte falso).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from notasbr.cadastros import cnpj_valido, cpf_valido
from tests.nfe_comum import ITEM_DECLARADO, NOTA_DECLARADA, autorizar_enviado, retorno_evento

CPF_SINTETICO = "11144477735"
CNPJ_SINTETICO = "11222333000181"
EMAIL_SINTETICO = "cliente.sintetico@example.com"
PEDIDO_COM_EMAIL = {
    "emitente": {
        "cnpj": CNPJ_SINTETICO,
        "nome": "Emitente Operacao",
        "ie": "1234567890",
        "crt": "3",
        "logradouro": "Rua das Notas",
        "numero": "55",
        "bairro": "Setor Fiscal",
        "municipio": "Goiania",
        "codigo_municipio": "5208707",
        "uf": "GO",
        "cep": "74000100",
    },
    "destinatario": {
        "documento": CPF_SINTETICO,
        "indicador_ie": "9",
        "nome": "Consumidor Operacao",
        "logradouro": "Avenida B",
        "numero": "200",
        "bairro": "Centro",
        "municipio": "Goiania",
        "codigo_municipio": "5208707",
        "uf": "GO",
        "cep": "74000200",
    },
    **NOTA_DECLARADA,
    "itens": [
        {
            **ITEM_DECLARADO,
            "codigo": "SKU-1",
            # Texto livre com e-mail: o campo próprio não existe no pedido v1 (desconhecido é 422).
            "descricao": f"Cerveja lata {EMAIL_SINTETICO}",
            "ncm": "22030000",
            "cfop": "5102",
            "unidade": "UN",
            "quantidade": "2",
            "valor_unitario": "5.00",
        }
    ],
}

# Candidatos a CPF/CNPJ: 11 ou 14 dígitos, com ou sem pontuação, **isolados** (a chave de acesso tem 44
# dígitos e carrega o CNPJ do emitente por desenho; ela não é o dado que a varredura procura).
_CPF = re.compile(r"(?<![\d.\-/])(?:\d{3}\.\d{3}\.\d{3}-\d{2}|\d{11})(?![\d.\-/])")
_CNPJ = re.compile(r"(?<![\d.\-/])(?:\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{14})(?![\d.\-/])")
#: Identificador aleatório que o próprio log escreve (uuid4, trace e span em hex): por sorteio, traz 11 algarismos
#: seguidos com dígito verificador de CPF. Só sai da varredura o campo do log com o formato exato.
_ID_DO_LOG = re.compile(
    r'"(?:request_id|trace_id|span_id|tenant_id|consumidor_id)": '
    r'"(?:[0-9a-f]{16}|[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"'
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_CHAVE_API = re.compile(r"\bnbc?_[A-Za-z0-9_-]{20,}")
_PEM = re.compile(r"-----BEGIN [A-Z ]*(?:PRIVATE KEY|CERTIFICATE|PKCS12)-----")


def achados_de_pii(texto: str, literais: Mapping[str, str] | None = None) -> list[str]:
    """Tipos de dado sensível encontrados no texto (`[]` = limpo).

    Padrões: CPF e CNPJ **com dígito verificador válido** (número qualquer de 11 ou 14 dígitos não é
    dado pessoal), e-mail, chave de API (`nb_`/`nbc_`) e PEM. `literais` casa o valor exato de segredos
    conhecidos do teste (senha do certificado, chave-mestra, o `.pfx` em base64 ou hex).
    """
    achados: list[str] = []
    sem_ids = _ID_DO_LOG.sub("", texto)
    if any(cpf_valido(m.group()) for m in _CPF.finditer(sem_ids)):
        achados.append("cpf")
    if any(cnpj_valido(m.group()) for m in _CNPJ.finditer(sem_ids)):
        achados.append("cnpj")
    if _EMAIL.search(texto):
        achados.append("email")
    if _CHAVE_API.search(texto):
        achados.append("chave_api")
    if _PEM.search(texto):
        achados.append("pem")
    for nome, valor in (literais or {}).items():
        if valor and valor in texto:
            achados.append(nome)
    return achados


async def emitir_nfe(cliente, cabecalho: Mapping[str, str], transporte_falso, *, idem: str) -> dict:
    """Emite uma NF-e (modelo 55) autorizada pelo transporte falso; devolve o corpo da resposta."""
    transporte_falso["impl"] = autorizar_enviado
    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=PEDIDO_COM_EMAIL,
        headers={**cabecalho, "Idempotency-Key": idem},
    )
    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    assert corpo["autorizada"] is True
    return corpo


async def cancelar_nfe(cliente, cabecalho: Mapping[str, str], transporte_falso, chave: str) -> dict:
    """Cancela a NF-e (evento 110111 aceito pelo transporte falso, `cStat` 135)."""
    transporte_falso["impl"] = None
    transporte_falso["resposta"] = retorno_evento(chave=chave)
    resposta = await cliente.post(
        f"/v1/nfe/{chave}/cancelar",
        json={"justificativa": "Cancelamento sintetico para o ensaio de operacao"},
        headers=cabecalho,
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["cstat"] == "135"
    return resposta.json()
