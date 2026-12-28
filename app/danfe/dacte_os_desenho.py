"""Desenho do DACTE OS no modelo do MOC CT-e 4.00, Anexo II (figuras 6.1 e 6.2), A4 retrato.

O canhoto, o cabeçalho e os quadros de componentes e de imposto são os do DACTE (`dacte_desenho`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from app.danfe.dacte_desenho import Cabecalho, Montagem, desenhar

if TYPE_CHECKING:
    from app.danfe.cteos import DadosDacteOS
    from app.danfe.dacte_desenho import Bloco, Dados


class _MontagemOS(Montagem):
    def prestacao(self) -> None:
        d = cast("DadosDacteOS", self.dados)
        lugares = [
            ("INÍCIO DA PRESTAÇÃO", d.inicio, 66),
            ("PERCURSO DO VEÍCULO", d.percurso, 68),
            ("TÉRMINO DA PRESTAÇÃO", d.termino, 66),
        ]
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
                ("CNPJ/CPF", d.tomador_documento, 70),
                ("IE", d.tomador_ie, 70),
                ("FONE", d.tomador_telefone, 60),
            ],
        ]
        self.blocos.append(("", [self.fila("PRESTAÇÃO", *lugares)]))
        self.blocos.append(("", [self.fila("TOMADOR", *linha) for linha in tomador]))

    def servico(self) -> None:
        d = cast("DadosDacteOS", self.dados)
        linha = (
            ("QUANTIDADE", d.quantidade, 30),
            ("DESCRIÇÃO DO SERVIÇO PRESTADO", d.descricao_servico, 170),
        )
        self.blocos.append(("INFORMAÇÕES DA PRESTAÇÃO DO SERVIÇO", [self.fila("SERVIÇO", *linha)]))

    def fim(self) -> None:
        d = cast("DadosDacteOS", self.dados)
        seguros = [
            self.fila(
                "SEGURO DA VIAGEM",
                ("RESPONSÁVEL", responsavel, 60),
                ("NOME DA SEGURADORA", seguradora, 90),
                ("NÚMERO DA APÓLICE", apolice, 50),
            )
            for responsavel, seguradora, apolice in d.seguros or [("", "", "")]
        ]
        rodoviario = [
            self.fila(
                "MODAL RODOVIÁRIO",
                ("TERMO DE AUTORIZAÇÃO DE FRETAMENTO", d.taf, 50),
                ("Nº DE REGISTRO ESTADUAL", d.registro_estadual, 40),
                ("PLACA DO VEÍCULO", d.placa, 30),
                ("RENAVAM DO VEÍCULO", d.renavam, 40),
                ("CNPJ/CPF", d.proprietario_documento, 40),
            )
        ]
        if d.proprietario_taf or d.proprietario_registro_estadual:
            rodoviario.append(
                self.fila(
                    "MODAL RODOVIÁRIO",
                    ("TAF DO PROPRIETÁRIO", d.proprietario_taf, 100),
                    ("REGISTRO ESTADUAL DO PROPRIETÁRIO", d.proprietario_registro_estadual, 100),
                )
            )
        uso = self.fila(
            "USO",
            ("USO EXCLUSIVO DO EMISSOR DO CT-E", d.uso_emissor, 140),
            ("RESERVADO AO FISCO", d.reservado_fisco, 60),
        )
        # As sobras de todos os quadros vão inteiras para as observações: nada é cortado em silêncio.
        textos = [d.observacoes, *self.ajuste.sobras]
        self.texto_corrido("OBSERVAÇÕES GERAIS", list(filter(None, textos)))
        self.blocos.append(("SEGURO DA VIAGEM", seguros))
        self.blocos.append(("INFORMAÇÕES ESPECÍFICAS DO MODAL RODOVIÁRIO", rodoviario))
        self.blocos.append(("", [(uso[0], max(uso[1], 16.0))]))


def _blocos(dados: DadosDacteOS) -> list[Bloco]:
    montagem = _MontagemOS(dados)
    montagem.prestacao()
    montagem.servico()
    montagem.componentes()
    montagem.imposto()
    montagem.fim()
    return montagem.blocos


def gerar_dacte_os(dados: DadosDacteOS) -> bytes:
    """Gera o DACTE OS em PDF."""

    def cabecalho(d: Dados) -> Cabecalho:
        d = cast("DadosDacteOS", d)
        return Cabecalho(
            titulo="DACTE OS",
            subtitulo=(
                "Documento Auxiliar do Conhecimento",
                "de Transporte Eletrônico para Outros Serviços",
            ),
            endereco=", ".join(filter(None, (d.emitente_endereco, d.emitente_bairro))),
            natureza=d.cfop_natureza,
        )

    return desenhar(f"DACTE OS {dados.chave}", dados, cabecalho, lambda: _blocos(dados))


__all__ = ["gerar_dacte_os"]
