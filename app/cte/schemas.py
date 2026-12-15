"""Schema de entrada HTTP para geração de CT-e.

Passo 1 de 5 da exposição na API (auditoria §25). Existe separado das dataclasses de domínio
porque a borda HTTP precisa de validação própria: campos obrigatórios, formatos e limites que o
gerador sozinho não impõe.

**Não contém `tenant_id`.** O tenant vem da API key (`app.api.deps.tenant_atual`); aceitá-lo no
corpo permitiria um cliente emitir no CNPJ de outro.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from app.core.identificadores import ChaveDeAcesso, CnpjNormalizado
from app.cte import PapelTomador
from app.cte.gerador import DadosCTe, Parte
from notasbr.cadastros import MENSAGEM_CNPJ_INVALIDO, forma_cnpj, forma_cnpj_ou_cpf
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave, normalizar_chave

#: CNPJ tem 14 dígitos; CPF, 11. Validado aqui para o erro sair como 422, não como exceção.
TAMANHO_CNPJ = 14
TAMANHO_CPF = 11


class ParteIn(BaseModel):
    nome: str = Field(min_length=1, max_length=60)
    #: CNPJ (alfanumérico aceito); máscara e minúscula viram a forma canônica.
    cnpj: CnpjNormalizado | None = Field(
        default=None, min_length=TAMANHO_CNPJ, max_length=TAMANHO_CNPJ
    )
    cpf: str | None = Field(default=None, min_length=TAMANHO_CPF, max_length=TAMANHO_CPF)
    ie: str | None = Field(default=None, min_length=2, max_length=14)
    municipio_ibge: str = Field(min_length=7, max_length=7, pattern=r"^\d{7}$")
    municipio: str = Field(min_length=1, max_length=60)
    uf: str = Field(min_length=2, max_length=2)
    logradouro: str = Field(default="RUA A", max_length=60)
    numero: str = Field(default="S/N", max_length=60)
    bairro: str = Field(default="CENTRO", max_length=60)

    @field_validator("cnpj")
    @classmethod
    def _cnpj_na_forma(cls, valor: str | None) -> str | None:
        if valor is not None and not forma_cnpj(valor):
            raise ValueError(MENSAGEM_CNPJ_INVALIDO)
        return valor

    @field_validator("cpf")
    @classmethod
    def _cpf_so_digitos(cls, valor: str | None) -> str | None:
        if valor is not None and not forma_cnpj_ou_cpf(valor):
            raise ValueError("CPF deve conter apenas dígitos")
        return valor

    def para_dominio(self) -> Parte:
        return Parte(
            nome=self.nome,
            cnpj=self.cnpj,
            cpf=self.cpf,
            ie=self.ie,
            municipio_ibge=self.municipio_ibge,
            municipio=self.municipio,
            uf=self.uf,
            logradouro=self.logradouro,
            numero=self.numero,
            bairro=self.bairro,
        )


class CTeIn(BaseModel):
    #: Omitidos, o motor reserva a próxima sequência e compõe a chave localmente.
    numero: int | None = Field(default=None, ge=1, le=999_999_999)
    serie: int = Field(ge=0, le=999)
    chave: ChaveDeAcesso | None = None
    emitente: ParteIn
    destinatario: ParteIn
    papel_tomador: PapelTomador
    valor_total: Decimal = Field(gt=0)
    peso: Decimal = Field(gt=0)
    produto: str = Field(min_length=1, max_length=120)
    data_emissao: datetime
    rntrc: str = Field(min_length=8, max_length=8, pattern=r"^\d{8}$")
    chaves_documentos: tuple[str, ...] = Field(min_length=1)

    @field_validator("chaves_documentos")
    @classmethod
    def _chaves_validas(cls, valor: tuple[str, ...]) -> tuple[str, ...]:
        canonicas = tuple(normalizar_chave(chave) for chave in valor)
        for chave in canonicas:
            if not forma_chave(chave):
                raise ValueError(f"cada chave de documento: {MENSAGEM_CHAVE_INVALIDA}")
        return canonicas

    def para_dominio(self, *, ambiente: str) -> DadosCTe:
        """Converte para o domínio. `ambiente` é o `tpAmb` ("1"/"2") escolhido pela rota, nunca o corpo."""
        if self.numero is None or self.chave is None:
            raise ValueError("número e chave devem ser preenchidos antes de converter para domínio")
        return DadosCTe(
            numero=self.numero,
            serie=self.serie,
            chave=self.chave,
            emitente=self.emitente.para_dominio(),
            destinatario=self.destinatario.para_dominio(),
            papel_tomador=self.papel_tomador,
            valor_total=self.valor_total,
            peso=self.peso,
            produto=self.produto,
            data_emissao=self.data_emissao,
            rntrc=self.rntrc,
            chaves_documentos=self.chaves_documentos,
            ambiente=ambiente,
        )
