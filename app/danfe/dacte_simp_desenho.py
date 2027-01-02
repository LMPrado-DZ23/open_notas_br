"""Desenho do DACTE do CT-e Simplificado em A4 retrato.

Nenhum manual traz modelo próprio dele (a NT CT-e 2024.002 só define o `tpImp` e o QR Code): valem as regras gerais do
MOC CT-e 4.00, Anexo II, com o canhoto, o cabeçalho e os quadros do DACTE (`dacte_desenho`) e um quadro por entrega,
que é como o XML do simplificado se organiza.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from app.danfe.comum import chave_em_blocos
from app.danfe.dacte_desenho import UTIL, Cabecalho, Montagem, desenhar

if TYPE_CHECKING:
    from app.danfe.ctesimp import DadosDacteSimp, EntregaDacte
    from app.danfe.dacte_desenho import Bloco, Dados

#: `infQ/tpMed` do `TCTeSimp` (documentação do XSD).
MEDIDAS = {
    "00": "CUBAGEM DA NF-e",
    "01": "CUBAGEM AFERIDA",
    "02": "PESO BRUTO DA NF-e",
    "03": "PESO BRUTO AFERIDO",
    "04": "PESO CUBADO",
    "05": "PESO BASE DO FRETE",
    "06": "PESO OPERACIONAL",
    "07": "CAIXAS",
    "08": "PALETES",
    "09": "SACAS",
    "10": "CONTAINERS",
    "11": "ROLOS",
    "12": "BOMBONAS",
    "13": "LATAS",
    "14": "LITRAGEM",
    "15": "MILHÃO DE BTU",
    "99": "OUTROS",
}


class _MontagemSimp(Montagem):
    def prestacao(self) -> None:
        d = cast("DadosDacteSimp", self.dados)
        linha = (
            ("UF DE INÍCIO DA PRESTAÇÃO", d.uf_inicio, 40),
            ("UF DE TÉRMINO DA PRESTAÇÃO", d.uf_fim, 40),
            ("CHAVE DO CT-e SUBSTITUÍDO", d.substituido, 120),
        )
        tomador = [
            [
                ("TOMADOR DO SERVIÇO", d.tomador_nome, 115),
                ("MUNICÍPIO", d.tomador_municipio, 60),
                ("CEP", d.tomador_cep, 25),
            ],
            [
                ("ENDEREÇO", d.tomador_endereco, 150),
                ("UF", d.tomador_uf, 10),
                ("PAÍS", d.tomador_pais, 40),
            ],
            [
                ("CNPJ/CPF", d.tomador_documento, 50),
                ("IE", d.tomador_ie, 45),
                ("FONE", d.tomador_telefone, 40),
                ("PAPEL DO TOMADOR", d.tomador_papel, 65),
            ],
        ]
        self.blocos.append(("", [self.fila("PRESTAÇÃO", *linha)]))
        self.blocos.append(("", [self.fila("TOMADOR", *campos) for campos in tomador]))

    def entrega(self, e: EntregaDacte) -> None:
        titulo = f"ENTREGA {e.numero}"
        lugares = (
            ("INÍCIO DA PRESTAÇÃO", e.inicio, 100),
            ("TÉRMINO DA PRESTAÇÃO", e.termino, 100),
        )
        valores = (
            ("VALOR DA PRESTAÇÃO", e.valor, 30),
            ("VALOR LÍQUIDO", e.valor_liquido, 30),
            ("VALOR A RECEBER", e.valor_receber, 30),
            ("IBS/CBS", e.ibscbs, 110),
        )
        filas = [self.fila(titulo, *lugares)]
        for inicio in range(0, len(e.componentes), 4):
            parte = [*e.componentes[inicio : inicio + 4], ("", ""), ("", ""), ("", "")][:4]
            filas.append(self.fila(titulo, *((nome, valor, UTIL / 4) for nome, valor in parte)))
        filas.append(self.fila(titulo, *valores))
        for tipo, documento in e.documentos:
            filas.append(
                self.fila(
                    titulo,
                    ("TP DOC.", tipo, 30),
                    ("DOCUMENTO", chave_em_blocos(documento) if tipo == "NF-e" else documento, 170),
                )
            )
        self.blocos.append((titulo, filas))

    def totais(self) -> None:
        d = cast("DadosDacteSimp", self.dados)
        linha = (
            ("VALOR TOTAL DA PRESTAÇÃO DO SERVIÇO", d.valor_total, 70),
            ("VALOR LÍQUIDO TOTAL", d.valor_liquido, 65),
            ("VALOR TOTAL A RECEBER", d.valor_receber, 65),
        )
        self.blocos.append(("VALORES TOTAIS DA PRESTAÇÃO", [self.fila("TOTAIS", *linha)]))


def _blocos(dados: DadosDacteSimp) -> list[Bloco]:
    montagem = _MontagemSimp(dados)
    montagem.prestacao()
    montagem.carga()
    for entrega in dados.entregas:
        montagem.entrega(entrega)
    montagem.totais()
    montagem.imposto()
    montagem.fim()
    return montagem.blocos


def desenhar_dacte_simplificado(dados: DadosDacteSimp) -> bytes:
    """O PDF do DACTE do CT-e Simplificado."""

    def cabecalho(d: Dados) -> Cabecalho:
        d = cast("DadosDacteSimp", d)
        return Cabecalho(
            titulo="DACTE",
            subtitulo=(
                "Documento Auxiliar do Conhecimento",
                "de Transporte Eletrônico Simplificado",
            ),
            endereco=d.emitente_endereco,
            natureza=d.cfop_natureza,
            quadro_inteiro="ENTREGA ",
        )

    titulo = f"DACTE CT-e Simplificado {dados.chave}"
    return desenhar(titulo, dados, cabecalho, lambda: _blocos(dados))


__all__ = ["desenhar_dacte_simplificado"]
