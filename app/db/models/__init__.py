"""Modelos ORM.

Importar este pacote registra **todas** as tabelas em `Base.metadata`. O Alembic
depende disso: um modelo que não é importado aqui simplesmente não existe para o
autogenerate nem para o `create_all` de teste, e o erro aparece só em runtime.
"""

from app.db.models.auditoria import AuditoriaEvento
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.consumidor import (
    Consumidor,
    CredencialConsumidor,
    CriacaoIdempotente,
    Empresa,
    EncerramentoDeCredenciais,
    Estabelecimento,
    UsoConsumidor,
    VinculoConsumidor,
)
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2, EventoV2, ReferenciaV2Removida
from app.db.models.credencial_municipal import CredencialMunicipalTenant
from app.db.models.credencial_transportador import CredencialTransportador
from app.db.models.distribuicao_dfe import DistribuicaoDfeControle, DistribuicaoDfeDocumento
from app.db.models.dlq import ItemDLQ
from app.db.models.documento_recebido import (
    DocumentoRecebido,
    EventoRecebido,
    PedidoEventoRecebido,
)
from app.db.models.enums import (
    AmbienteFiscal,
    OrigemFatura,
    ProvedorFiscal,
    ProvedorGuia,
    StatusApuracao,
    StatusCancelamentoNfce,
    StatusConsultaReciboNfce,
    StatusFatura,
    StatusLote,
    StatusRegularizacao,
    StatusTenant,
    StatusWebhook,
    TipoDocumento,
)
from app.db.models.exportacao import Exportacao, ExportacaoItem, ExportacaoParte
from app.db.models.frete import FreteAutorizacao, FreteCredencial
from app.db.models.importacao import Importacao, ImportacaoLinha
from app.db.models.integra_contador import (
    CredencialIntegraContador,
    LimiteIntegraContador,
    OperacaoIntegraContador,
    ProcuradorIntegraContador,
    UsoIntegraContador,
)
from app.db.models.invoice import (
    FiscalDocument,
    Invoice,
    InvoiceEvent,
    NfeEventoRTC,
    NfeManifestacao,
)
from app.db.models.logo_emitente import LogoEmitente
from app.db.models.municipio import MunicipioNFSe
from app.db.models.nfce_cancelamento import NfceCancelamento
from app.db.models.nfce_consulta_recibo import NfceConsultaRecibo
from app.db.models.nfce_regularizacao import NfceRegularizacao
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal, StatusLoteMunicipal
from app.db.models.numeracao import NumeracaoIdentidade, NumeracaoNFe
from app.db.models.ops import BatchJob, TaxAssessment, WebhookDelivery
from app.db.models.procuracao import Procuracao
from app.db.models.produtor_rural import ProdutorRural
from app.db.models.rbac import (
    CredencialServico,
    Papel,
    PapelPermissao,
    Usuario,
    UsuarioPapel,
)
from app.db.models.responsavel_tecnico import CsrtTenant, ResponsavelTecnicoTenant
from app.db.models.servico import ChaveDeServico, Servico
from app.db.models.tax import CalculoAudit, TenantAliquotaIbsCbs
from app.db.models.tenant import ChaveDeTenant, Tenant, TenantCertificate, TenantFiscalConfig
from app.db.models.vendas import RegrasDocumento, Venda
from app.db.models.webservice_sefaz import WebserviceSefaz

__all__ = [
    "AmbienteFiscal",
    "AuditoriaEvento",
    "BatchJob",
    "CalculoAudit",
    "CertificadoUso",
    "ChaveDeServico",
    "ChaveDeTenant",
    "Consumidor",
    "CredencialConsumidor",
    "CredencialIntegraContador",
    "CredencialMunicipalTenant",
    "CredencialServico",
    "CredencialTransportador",
    "CriacaoIdempotente",
    "CsrtTenant",
    "DistribuicaoDfeControle",
    "DistribuicaoDfeDocumento",
    "DocumentoContingencia",
    "DocumentoRecebido",
    "DocumentoV2",
    "Empresa",
    "EncerramentoDeCredenciais",
    "Estabelecimento",
    "EventoRecebido",
    "EventoV2",
    "Exportacao",
    "ExportacaoItem",
    "ExportacaoParte",
    "FiscalDocument",
    "FreteAutorizacao",
    "FreteCredencial",
    "Importacao",
    "ImportacaoLinha",
    "Invoice",
    "InvoiceEvent",
    "ItemDLQ",
    "LimiteIntegraContador",
    "LogoEmitente",
    "MunicipioNFSe",
    "NfceCancelamento",
    "NfceConsultaRecibo",
    "NfceRegularizacao",
    "NfeEventoRTC",
    "NfeManifestacao",
    "NfseLoteMunicipal",
    "NumeracaoIdentidade",
    "NumeracaoNFe",
    "OperacaoIntegraContador",
    "OrigemFatura",
    "Papel",
    "PapelPermissao",
    "PedidoEventoRecebido",
    "Procuracao",
    "ProcuradorIntegraContador",
    "ProdutorRural",
    "ProvedorFiscal",
    "ProvedorGuia",
    "ReferenciaV2Removida",
    "RegrasDocumento",
    "ResponsavelTecnicoTenant",
    "Servico",
    "StatusApuracao",
    "StatusCancelamentoNfce",
    "StatusConsultaReciboNfce",
    "StatusFatura",
    "StatusLote",
    "StatusLoteMunicipal",
    "StatusRegularizacao",
    "StatusTenant",
    "StatusWebhook",
    "TaxAssessment",
    "Tenant",
    "TenantAliquotaIbsCbs",
    "TenantCertificate",
    "TenantFiscalConfig",
    "TipoDocumento",
    "UsoConsumidor",
    "UsoIntegraContador",
    "Usuario",
    "UsuarioPapel",
    "Venda",
    "VinculoConsumidor",
    "WebhookDelivery",
    "WebserviceSefaz",
]
