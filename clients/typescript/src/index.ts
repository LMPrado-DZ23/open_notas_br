/**
 * Cliente TypeScript do open_notas_br — **somente rotas que existem**.
 *
 * Regra de honestidade: se a rota não existe na API, este arquivo não tem o método. Não há
 * `emitirNfce`, `cartaCorrecao`, `inutilizar` nem `manifestar` porque não há endpoint para eles; um método
 * que sempre lança erro só transfere a mentira para o autocomplete do ERP.
 *
 * O que este cliente cobre hoje:
 * - tenant, configuração fiscal e certificado A1;
 * - venda paga → NFS-e pelo conector DZ23 (idempotente por `evento_id`);
 * - emissão direta de NFS-e, consulta, cancelamento, representação (PDF) e DANFSe;
 * - NF-e modelo 55: gerar, **emitir** (normal, SVC-AN/SVC-RS e EPEC), status do serviço, situação por chave,
 *   reconciliação, recibo e DANFE;
 * - contingência (NF-e, NFC-e e MDF-e): listar, consultar, transmitir depois com a mesma chave, reenviar EPEC e
 *   imprimir em contingência (`/v1/contingencia`);
 * - erro tipado com `codigo` estável (o ERP compara código, nunca mensagem).
 *
 * O contrato completo está em `docs/integrations/dz23.md`.
 */

/** Resultado de `POST /v1/nfe/emitir`. `autorizada` só é `true` com protocolo do autorizador. */
export interface NfeEmitida {
  chave: string;
  numero: number;
  serie: number;
  cstat: string;
  autorizada: boolean;
  protocolo: string | null;
  recibo: string | null;
  motivo: string | null;
  xml_autorizado: string | null;
  ja_existia: boolean;
  /** Presente quando a emissão foi em contingência (tpEmis 4, 6, 7 ou 9). */
  contingencia?: Contingencia | null;
}

/** Estado da contingência de um documento (`GET /v1/contingencia/{chave}`). Não é prova de autorização. */
export interface Contingencia {
  chave: string;
  modelo: string;
  tp_emis: string;
  modalidade: string;
  autorizador: string;
  status: "pendente" | "autorizada" | "rejeitada" | "sem_confirmacao" | "epec_recusado";
  dh_cont: string | null;
  justificativa: string | null;
  emitido_em: string;
  prazo_transmissao: string | null;
  prazo_regra: string;
  fora_do_prazo: boolean;
  tentativas: number;
  ultimo_cstat: string | null;
  ultimo_motivo: string | null;
  transmitido_em: string | null;
  autorizado_em: string | null;
  epec_cstat: string | null;
  epec_motivo: string | null;
  epec_protocolo: string | null;
  epec_registrado_em: string | null;
  fonte: string;
}

/** `POST /v1/contingencia/{chave}/transmitir`. `autorizado` só com protocolo gravado. */
export interface TransmissaoContingencia {
  contingencia: Contingencia;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  autorizado: boolean;
  ja_autorizado: boolean;
}

/** `GET /v1/nfe/status`. */
export interface NfeStatus {
  uf: string;
  ambiente: string;
  cstat: string;
  motivo: string | null;
  circuito: string;
  observacao: string;
}

/** `GET /v1/nfe/{chave}/situacao`. */
export interface NfeSituacao {
  chave: string;
  cstat: string;
  motivo: string | null;
  autorizada: boolean;
  protocolo: string | null;
}

/** `POST /v1/nfe/{chave}/reconciliar`. */
export interface NfeReconciliacao extends NfeSituacao {
  xml_autorizado: string | null;
  documento_autorizado: boolean;
}

/** `POST /v1/nfe/recibos/{recibo}`. */
export interface NfeRecibo {
  recibo: string;
  cstat: string;
  motivo: string | null;
  processado: boolean;
  em_processamento: boolean;
  autorizadas: number;
  documentos_atualizados: number;
  chaves: string[];
}

/** Código do catálogo de erros: causa (`mensagem`), ação (`proxima_acao`) e se adianta repetir. */
export interface ErroCatalogo {
  codigo: string;
  status: number;
  titulo: string;
  mensagem: string;
  proxima_acao: string;
  retryable: boolean;
  origem: string;
}

/** Roteiro de credenciamento de uma UF para um documento. `conferido: false` = roteiro genérico. */
export interface RoteiroCredenciamento {
  uf: string;
  documento: string;
  status: string;
  conferido: boolean;
  exige_acao_da_software_house: boolean;
  credenciamento: string | null;
  homologacao_separada: boolean | null;
  onde_gerar_csc: string | null;
  passos: Array<{ titulo: string; detalhe: string | null }>;
  observacoes: string[];
}

/** Município do padrão nacional da NFS-e, com adesão e população. */
export interface MunicipioNfse {
  uf: string;
  municipio: string;
  cnpj: string;
  status_convenio: string;
  atende_padrao_nacional: boolean;
  populacao: number | null;
  inicio_vigencia: string;
}

/** Resultado de uma manifestação registrada. */
/** Evento da reforma (IBS/CBS) registrado no autorizador. */
export interface EventoRtcRegistrado {
  chave: string;
  tipo_evento: string;
  descricao: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  ja_estava_registrado: boolean;
}

export interface ManifestacaoRegistrada {
  chave: string;
  tipo_evento: string;
  descricao: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  ja_estava_registrada: boolean;
}

/** Documento recebido por distribuição DF-e. */
export interface DocumentoRecebido {
  nsu: string;
  schema: string;
  chave: string | null;
  recebido_em: string;
  xml: string;
}

/** Resultado da simulação: valores por item, totais e o critério de arredondamento. */
/** Resposta de `POST /v1/tributario/simples/previa`: valores em texto decimal, nunca number. */
export interface PreviaSimples {
  anexo: string;
  competencia: string;
  rbt12: string;
  receita_mes: string;
  faixa: {
    numero: number;
    de: string;
    ate: string;
    aliquota_nominal: string;
    valor_a_deduzir: string;
    texto_original: string[];
  };
  aliquota_efetiva: string;
  aliquota_efetiva_exata: string;
  valor_devido: string;
  partilha: Array<{
    tributo: string;
    percentual: string;
    valor_exato: string;
    valor: string;
    ajuste_residuo: string;
  }>;
  passos: string[];
  formula: string;
  fonte_formula: string;
  regra_arredondamento: string;
  versao_regra: string;
  vigencia_inicio: string;
  vigencia_fim_exclusivo: string;
  fontes: Array<{ documento: string; referencia: string; arquivo: string; sha256: string }>;
}

/** Resposta de `POST /v1/tributario/regime/calcular`: valores em texto decimal, nunca number. */
export interface CalculoPorRegime {
  regime: "simples_nacional" | "mei" | "lucro_presumido" | "lucro_real";
  tributos: Array<{
    tributo: string;
    situacao: "calculado" | "pendente" | "nao_aplicavel";
    base: string | null;
    aliquota: string | null;
    reducao_base: string | null;
    valor: string | null;
    fundamento: string;
    passos: string[];
    detalhes: Record<string, string>;
    motivo: string | null;
    fonte_faltante: string | null;
    fontes: Array<{ documento: string; arquivo: string; sha256: string }>;
  }>;
  grupos_nfe: Record<string, Record<string, unknown>> | null;
  versao_regra: string;
  regra_arredondamento: string;
}

export interface SimulacaoDocumento {
  itens: Array<{
    descricao: string | null;
    quantidade: string;
    valor_unitario: string;
    valor_total: string;
    base: string;
    tributos: Array<{ tributo: string; base: string; aliquota: string; valor: string; modo: string }>;
    total_tributos: string;
  }>;
  valor_produtos: string;
  total_tributos: string;
  total_documento: string;
  memoria: Record<string, string>;
}

/** Memória de cálculo devolvida pela API: valor, casas e o critério de arredondamento. */
export interface CalculoTributo {
  tributo: string;
  base: string;
  aliquota: string;
  valor: string;
  casas: number;
  modo: string;
  fonte_casas: string;
  fonte_modo: string;
}

/** Desfecho de uma inutilização de numeração. `homologada` só é `true` com cStat 102. */
export interface NfeInutilizacao {
  cuf: string;
  ano: string;
  serie: string;
  numero_inicial: string;
  numero_final: string;
  cstat: string | null;
  motivo: string | null;
  protocolo: string | null;
  homologada: boolean;
}

/** Desfecho de um evento de NF-e (cancelamento ou carta de correção). */
export interface NfeEvento {
  chave: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  /** `true` quando o evento está registrado — inclusive no caso de duplicidade (cStat 573). */
  registrado: boolean;
  ja_estava_registrado: boolean;
  /**
   * `true` quando o cancelamento voltou 573 e a consulta de situação não trouxe a prova do evento: a nota ainda
   * não está marcada como cancelada. Repita o pedido para consultar de novo.
   */
  cancelamento_a_confirmar?: boolean;
}

/**
 * `POST /v1/nfce/{chave}/cancelamento-substituicao` — desfecho do evento 110112 (NT 2018.004).
 *
 * `cstat` é o literal da autoridade. `ja_estava_registrado: true` = nada foi enviado agora (repetição ou 573).
 */
export interface NfceCancelamentoSubstituicao {
  chave: string;
  chave_substituta: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  registrado: boolean;
  ja_estava_registrado: boolean;
}

/** `GET /v1/nfce/epec/servicos` — um serviço do EPEC da NFC-e (SEFAZ-SP), sem consultar a SEFAZ. */
export interface ServicoEpecNfce {
  servico: string;
  ambiente: "producao" | "homologacao";
  uf: string;
  /** Exatamente como está na página oficial da SEFAZ-SP. */
  url_na_fonte: string;
  /** `false`: o motor recusa usar o serviço; `pendencias` diz por quê. */
  utilizavel: boolean;
  pendencias: string[];
}

/** Página da lista de notas emitidas. `proxima_pagina` é cursor opaco. */
export interface ListaDocumentos {
  itens: Array<{
    chave: string | null;
    numero: string | null;
    serie: string | null;
    cstat: string | null;
    motivo: string | null;
    protocolo: string | null;
    autorizado: boolean;
    criado_em: string;
  }>;
  proxima_pagina: string | null;
}

/** Códigos estáveis do catálogo de erros. Comparar `codigo`, nunca `message`. */
export type CodigoErro =
  | "ALIQUOTA_INFORMADA_NAO_ENCONTRADA"
  | "ALIQUOTA_ISS_AUSENTE"
  | "ALIQUOTA_REFERENCIA_AUSENTE"
  | "ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE"
  | "AMBIENTE_PRODUCAO_NAO_HABILITADO"
  | "APURACAO_PENDENTE"
  | "AUTORIZADOR_INACESSIVEL"
  | "AUTORIZADOR_RECUSOU"
  | "AUTORIZADOR_TIMEOUT"
  | "CALCULO_TRIBUTARIO_INVALIDO"
  | "CANCELAMENTO_NFCE_CONFLITO"
  | "CAPACIDADE_INDISPONIVEL"
  | "CERTIFICADO_AUSENTE"
  | "CSC_AUSENTE"
  | "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
  | "CERTIFICADO_VENCIDO"
  | "CERTIFICADO_AMBIGUO"
  | "CERTIFICADO_CADEIA_INVALIDA"
  | "CERTIFICADO_REVOGADO"
  | "CONTINGENCIA_NAO_SUPORTADA"
  | "COTA_EXCEDIDA"
  | "DISTRIBUICAO_EM_ESPERA"
  | "LOTE_DFE_INCONSISTENTE"
  | "MANIFESTACAO_RECUSADA"
  | "RECEBIDO_SEM_XML_COMPLETO"
  | "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO"
  | "NFSE_ROTA_INDEFINIDA"
  | "NFSE_MUNICIPIO_SEM_REGISTRO"
  | "NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER"
  | "NFSE_REGISTRO_MUNICIPAL_INCOMPLETO"
  | "NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL"
  | "NFSE_MUNICIPIO_NAO_HOMOLOGADO"
  | "NFSE_CREDENCIAL_MUNICIPAL_AUSENTE"
  | "NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO"
  | "NFSE_CINDOP_INVALIDO"
  | "DOCUMENTO_NAO_ENCONTRADO"
  | "DOCUMENTO_SEM_XML_AUTORIZADO"
  | "ENTREGA_NAO_ENCONTRADA"
  | "ESCOPO_INSUFICIENTE"
  | "EVENTO_FORA_DO_PRAZO"
  | "EVENTO_INEXISTENTE_NO_MODELO"
  | "EVENTO_NAO_ENCONTRADO"
  | "EVENTO_NAO_PERMITIDO_NO_ESTADO"
  | "EVENTO_SEQUENCIA_EM_USO"
  | "IDEMPOTENCIA_CABECALHO_DIVERGENTE"
  | "IDEMPOTENCIA_CONFLITO"
  | "IDEMPOTENCIA_EM_ANDAMENTO"
  | "LIMITADOR_INDISPONIVEL"
  | "MODELO_SEM_MOTOR"
  | "MUNICIPIO_NAO_ADERENTE"
  | "NFCE_NAO_SUPORTADA"
  | "NFE_REFORMA_SEM_FONTE"
  | "NUMERO_EM_USO"
  | "PEDIDO_INVALIDO"
  | "REGRA_LEIAUTE"
  | "REPRESENTACAO_BLOQUEADA"
  | "SIMPLES_NAO_SUPORTADO"
  | "SIMPLES_SEM_TABELA_VIGENTE"
  | "SIMULACAO_FISCAL_DESABILITADA"
  | "TENTATIVA_ANTERIOR_NAO_FINAL"
  | "TOTAL_DIVERGENTE"
  | "TRANSMISSAO_NAO_DISPONIVEL"
  | "TRIBUTO_INCONSISTENTE"
  | "TRIBUTO_NAO_SUPORTADO"
  | "VENDA_NAO_ENCONTRADA"
  | "CSRT_LIMITE_DA_UF"
  | "EXPORTACAO_NAO_ENCONTRADA"
  | "EXPORTACAO_LIMITE"
  | "EXPORTACAO_NAO_CONCLUIDA"
  | "EXPORTACAO_EXPIRADA"
  | "EXPORTACAO_FORA_DA_DELEGACAO";

/** `VendaOut` — a venda, a regra que decidiu e o documento pedido (`/v2/vendas`). */
export interface Venda {
  referencia: string;
  estado: "aguardando_gatilho" | "sem_regra" | "documento_solicitado";
  ja_existia: boolean;
  gatilho: string | null;
  regra: Record<string, unknown> | null;
  regras_versao: number | null;
  pagamento_confirmado_em: string | null;
  documento: {
    modelo: "nfe" | "nfce" | "nfse";
    referencia: string;
    estado: string;
    chave: string | null;
    numero: number | null;
    serie: number | null;
  } | null;
}

/** Um item do `GET /v2/preflight`: `bloqueia` decide se a empresa está pronta para emitir. */
export interface ItemPreflight {
  item: string;
  situacao: "ok" | "falta" | "pendente_confirmacao_oficial" | "acao_externa" | "opcional" | "nao_se_aplica";
  bloqueia: boolean;
  detalhe: string;
  dependencia: string | null;
  fonte: string | null;
}

/** Ambiente do contrato v2 para documentos recebidos (não há simulação de distribuição). */
export type AmbienteRecebido = "homologacao" | "producao";
/**
 * Modelos com motor de distribuição em `/v2/recebidos` (outro modelo é 501 `MODELO_SEM_MOTOR`). O CT-e OS (modelo
 * 67) que vier na distribuição do CT-e entra como `cte`.
 */
export type ModeloRecebido = "nfe" | "mdfe" | "cte";
/** Sigla da UF (tabela do IBGE): `cUFAutor` do pedido de distribuição do CT-e. */
export type UfAutor =
  | "AC" | "AL" | "AM" | "AP" | "BA" | "CE" | "DF" | "ES" | "GO" | "MA" | "MG" | "MS" | "MT" | "PA"
  | "PB" | "PE" | "PI" | "PR" | "RJ" | "RN" | "RO" | "RR" | "RS" | "SC" | "SE" | "SP" | "TO";
export type ManifestacaoRecebido = "ciencia" | "confirmacao" | "desconhecimento" | "nao_realizada";

/** `RecebidoOut` — um documento recebido, um por chave (`GET /v2/recebidos`). */
export interface Recebido {
  modelo: string;
  direcao: "recebido" | "tomado";
  chave: string;
  /** Último NSU que alterou o documento (resumo, nota completa ou evento). */
  nsu: string;
  ambiente: AmbienteRecebido;
  interessado: string;
  /** `resumo` só existe na NF-e antes da ciência; o MDF-e e o CT-e chegam sempre `completo`. */
  tipo: "resumo" | "completo";
  situacao: "autorizada" | "denegada" | "cancelada";
  emitente: { documento: string | null; nome: string | null };
  emissao: string | null;
  /** `vNF` na NF-e; `vCarga` (valor da carga) no MDF-e; `vTPrest` (valor da prestação) no CT-e e no CT-e OS. */
  valor_cents: number | null;
  protocolo: string | null;
  autorizado_em: string | null;
  /** Só NF-e: o MDF-e e o CT-e não têm manifestação do destinatário. */
  manifestacao: ManifestacaoRecebido | null;
  manifestacao_em: string | null;
  /** XML e PDF só existem com `true` (na NF-e, depois da ciência e da sincronização seguinte). */
  xml_completo: boolean;
}

/** `RecebidoDetalheOut` — o recebido com os eventos distribuídos para a chave. */
export interface RecebidoDetalhe extends Recebido {
  eventos: Array<{
    nsu: string;
    tipo_evento: string;
    descricao: string | null;
    sequencia: number;
    autor: string;
    ocorrido_em: string;
    protocolo: string | null;
    registrado: boolean;
  }>;
}

/** `SincronizacaoOut` — o que um lote da distribuição gravou. */
export interface SincronizacaoRecebidos {
  modelo: string;
  ambiente: AmbienteRecebido;
  interessado: string;
  modo: "distNSU" | "consNSU";
  cstat: string;
  motivo: string | null;
  ultimo_nsu: string;
  max_nsu: string;
  nsus_gravados: number;
  nsus_repetidos: number;
  nsus_recusados: string[];
  documentos_novos: number;
  documentos_atualizados: number;
  lacunas: string[];
  /** Antes disto o Ambiente Nacional não deve ser consultado (429 `DISTRIBUICAO_EM_ESPERA`). */
  proxima_consulta_em: string | null;
  motivo_espera: "sem_documentos" | "consumo_indevido" | null;
  deve_continuar: boolean;
}

/**
 * Corpo do webhook `recebido.novo`: um por documento novo da distribuição (nunca por atualização ou repetição).
 * Sem XML nem emitente: consulte `GET /v2/recebidos/{chave}` para o resto.
 */
export interface AvisoRecebidoNovo {
  chave: string;
  modelo: ModeloRecebido;
  direcao: "recebido" | "tomado";
  ambiente: AmbienteRecebido;
  interessado: string;
  tipo: "resumo" | "completo";
  ocorrido_em: string;
}

/** Desambiguação de uma chave recebida em mais de um ambiente ou por mais de um CNPJ. */
export interface EscopoRecebido {
  ambiente?: AmbienteRecebido;
  interessado?: string;
}

/** Corpo `application/problem+json` devolvido pela API. */
export interface Problema {
  type: string;
  title: string;
  status: number;
  detail: string;
  origem?: string;
  retryable?: boolean;
  /** Presente nos erros do catálogo. */
  codigo?: CodigoErro;
  /** O que fazer sem abrir o código. */
  proxima_acao?: string;
  [extra: string]: unknown;
}

/** Erro de cliente com status e código preservados. `retryable=false` significa: não insista. */
/** Exportação de XML em lote (ADR 0025): o que pedir. Período pela data de emissão, com fuso. */
export interface PedidoExportacao {
  inicio: string;
  fim: string;
  documentos?: Array<"nfe" | "nfce" | "nfse" | "cte" | "cteos" | "mdfe">;
  direcoes?: Array<"emitidos" | "recebidos">;
  situacoes?: Array<"autorizado" | "cancelado" | "denegado" | "rejeitado" | "pendente">;
  incluir_eventos?: boolean;
}

/** `ExportacaoOut` — estado, progresso, contagem do manifesto e, pronto, o arquivo (tamanho e SHA-256). */
export interface Exportacao {
  id: string;
  estado: "pendente" | "processando" | "concluida" | "falhou" | "cancelada" | "expirada";
  etapa: "coleta" | "montagem" | "fim";
  solicitante: string;
  acesso_delegado: boolean;
  inicio: string;
  fim: string;
  documentos: string[];
  direcoes: string[];
  situacoes: string[];
  incluir_eventos: boolean;
  corte_em: string;
  criada_em: string;
  progresso: { total_itens: number; itens_processados: number };
  tentativas: number;
  erro?: string | null;
  contagem?: Record<string, unknown> | null;
  arquivo?: { bytes: number; sha256: string; partes: number; download: string } | null;
  concluida_em?: string | null;
  expira_em?: string | null;
}

export class ErroApi extends Error {
  readonly status: number;
  readonly codigo: CodigoErro | undefined;
  readonly proximaAcao: string | undefined;
  readonly retryable: boolean;
  readonly problema: Problema;

  constructor(problema: Problema) {
    super(problema.detail ?? problema.title ?? `HTTP ${problema.status}`);
    this.name = "ErroApi";
    this.status = problema.status;
    this.codigo = problema.codigo;
    this.proximaAcao = problema.proxima_acao;
    this.retryable = problema.retryable ?? problema.status >= 500;
    this.problema = problema;
  }
}

export interface TenantCriado {
  id: string;
  slug: string;
  nome: string;
  status: string;
  email_contato?: string | null;
  api_key_prefix: string;
  webhook_url?: string | null;
  created_at: string;
  /** Aparece **uma vez**, na criação. */
  api_key: string;
  /** Segredo do HMAC do webhook. */
  webhook_secret?: string | null;
}

export interface ConfigFiscal {
  municipio_ibge: string;
  uf: string;
  ambiente: "homologacao" | "producao";
  codigo_tributacao_nacional: string;
  serie_dps: string;
  aliquota_iss: number;
  simples_nacional?: boolean;
}

/** Alíquotas de IBS/CBS que o contribuinte informa para um ano sem referência oficial (frações 0..1). */
export interface AliquotaIbsCbsIn {
  aliquota_cbs: string | number;
  aliquota_ibs: string | number;
  /** Ato ou norma que sustenta as alíquotas. Obrigatório. */
  fonte_ato: string;
}

export interface AliquotaIbsCbs {
  ano: number;
  aliquota_cbs: string;
  aliquota_ibs: string;
  fonte_ato: string;
  /** Prefixo da API key que gravou por último. */
  informado_por: string;
  /** O ano ganhou referência oficial depois da gravação: a apuração usa a oficial. */
  ignorada_pela_referencia_oficial: boolean;
  created_at: string;
  updated_at: string;
}

export interface Certificado {
  id: string;
  apelido?: string | null;
  valido_de?: string | null;
  valido_ate?: string | null;
  ativo?: boolean;
}

export interface VendaDz23 {
  evento_id: string;
  valor: number;
  descricao: string;
  competencia?: string;
  cliente?: { nome?: string; documento?: string; email?: string };
  pedido_id?: string;
}

export interface Emissao {
  valor: number;
  descricao: string;
  competencia?: string;
  tomador_documento?: string;
  tomador_nome?: string;
  tomador_email?: string;
  referencia_externa?: string;
  ambiente?: "homologacao" | "producao";
  municipio_ibge?: string;
  idempotency_key?: string;
  /** Grupos da NT 009 (DPS nacional); formato em `GruposNt009In` do OpenAPI. Recusados na rota municipal. */
  ajuste_bc?: Record<string, unknown>;
  atividade_evento?: Record<string, unknown>;
  imovel?: Record<string, unknown>;
  bens_moveis?: { ncm: string; descricao: string; quantidade: number }[];
  condominios?: Record<string, unknown>;
}

/**
 * Substituição de NFS-e (`POST /v1/emissoes/{invoice_id}/substituicao`): o serviço da substituta e o motivo.
 *
 * NFS-e nacional: `codigo_cancelamento` é o `cMotivo` da substituição ("01" a "05" ou "99") e `motivo` (15 a 255
 * caracteres) é obrigatório com "99"; a competência é a da substituída. NFS-e municipal ABRASF 2.04: "1" a "5".
 */
export interface SubstituicaoNfse {
  valor: number;
  descricao: string;
  competencia?: string;
  tomador_documento?: string;
  tomador_nome?: string;
  tomador_email?: string;
  referencia_externa?: string;
  codigo_cancelamento: "01" | "02" | "03" | "04" | "05" | "99" | "1" | "2" | "3" | "4" | "5";
  motivo?: string;
}

/** Um serviço do lote de RPS (`POST /v1/nfse/lotes-rps`): os campos de negócio de `Emissao`. */
export interface ItemLoteRps {
  valor: number;
  descricao: string;
  competencia?: string;
  tomador_documento?: string;
  tomador_nome?: string;
  tomador_email?: string;
  referencia_externa?: string;
}

export interface LoteRps {
  itens: ItemLoteRps[];
  ambiente?: "homologacao" | "producao";
  municipio_ibge?: string;
  /** `RecepcionarLoteRpsSincrono`: as notas voltam na própria chamada. */
  sincrono?: boolean;
}

/** Lote de RPS da NFS-e municipal ABRASF 2.04: `enviado` espera `consultarLoteRps` até sair da fila. */
export interface LoteRpsSituacao {
  id: string;
  status: "enviando" | "enviado" | "processado" | "rejeitado" | "ambiguo";
  municipio_ibge: string;
  ambiente: "homologacao" | "producao";
  numero_lote: number;
  protocolo: string | null;
  situacao_municipio: "1" | "2" | "3" | "4" | null;
  mensagem: string | null;
  itens: {
    invoice_id: string;
    rps_numero: number;
    rps_serie: string;
    status: string;
    chave: string | null;
    erro: string | null;
  }[];
  ja_existia: boolean;
}

export interface ConsultaNfseMunicipal {
  pagina: number | null;
  notas: {
    numero: string;
    codigo_verificacao: string;
    data_emissao: string;
    cancelada: boolean;
    prestador: string | null;
    rps_numero: number | null;
    rps_serie: string | null;
  }[];
  mensagens: { codigo: string; mensagem: string; correcao: string | null }[];
}

export interface Cancelamento {
  c_motivo: string;
  x_motivo: string;
}

export interface Procedencia {
  fonte: string;
  sha256_origem: string;
  extraido_em: string;
  aviso?: string | null;
}

export interface ItemNcm {
  codigo: string;
  descricao: string;
  inicio: string;
  fim: string;
  vigente: boolean;
}

export interface ListaNcm {
  total: number;
  tamanho_tabela: number;
  itens: ItemNcm[];
  procedencia: Procedencia;
}

export interface ItemNbs {
  codigo: string;
  descricao: string;
  formato_origem: string;
  nivel: number;
}

export interface ListaNbs {
  total: number;
  tamanho_tabela: number;
  itens: ItemNbs[];
  procedencia: Procedencia;
}

export interface ItemCest {
  cest: string;
  item: string;
  descricao: string;
  ncms: string[];
  ncm_texto: string;
  ncm_parcial: boolean;
  revogado: boolean;
  contexto: string;
}

export interface ListaCest {
  total: number;
  tamanho_tabela: number;
  itens: ItemCest[];
  procedencia: Procedencia;
}

export interface ItemPedidoNfe {
  codigo?: string;
  descricao: string;
  ncm: string;
  cfop: string;
  unidade: string;
  quantidade: number | string;
  valor_unitario: number | string;
  desconto?: number | string;
  cst?: string;
  aliquota_icms?: number | string;
  valor_icms?: number | string;
}

export interface Endereco {
  logradouro: string;
  numero: string;
  bairro: string;
  municipio: string;
  codigo_municipio: string;
  uf: string;
  cep: string;
}

export interface PedidoNfe {
  emitente: Endereco & { cnpj: string; nome: string; ie: string; crt: string; telefone?: string };
  destinatario: Endereco & { documento: string; nome: string };
  itens: ItemPedidoNfe[];
  natureza_operacao?: string;
  modelo?: "55";
  ambiente?: "1" | "2";
  modalidade_frete?: string;
  informacoes_adicionais?: string;
  incluir_ibscbs?: boolean;
  validar_ncm?: boolean;
  /** 1 normal; 4 EPEC; 6 SVC-AN; 7 SVC-RS (a SVC tem de ser a da UF do emitente). */
  tipo_emissao?: "1" | "4" | "6" | "7";
  /** Obrigatório fora da emissão normal: `dhCont` e `xJust` (15 a 256). */
  contingencia?: { dh_cont: string; justificativa: string };
}

export interface NfeGerada {
  chave: string;
  xml: string;
  assinado: boolean;
  transmitido: false;
}

/** Estados da intenção local de cancelamento de NFC-e. Nenhum equivale a evento aceito pela SEFAZ. */
export type StatusCancelamentoNfce = "pending" | "simulated_accepted" | "simulated_rejected";

/** `POST|GET /v1/nfce/{chave}/cancelamento` — evento 110111 transmitido; `registrado`/`autorizada` só com a prova. */
export interface CancelamentoNfce {
  chave: string;
  justificativa: string;
  status: StatusCancelamentoNfce;
  cstat?: string;
  motivo?: string | null;
  simulada: boolean;
  aceito_sinteticamente?: boolean;
  autorizada?: boolean;
  protocolo?: string | null;
  evento_preparado?: boolean;
  evento_preparado_em?: string | null;
  tipo_evento?: string | null;
  sequencia?: number | null;
  registrado?: boolean;
  ja_estava_registrado?: boolean;
  cancelamento_a_confirmar?: boolean;
}

/** Estados da regularização de NFC-e off-line (`authorized` só com a prova gravada; os sintéticos só em /simular). */
export type StatusRegularizacaoNfce =
  | "pending"
  | "processing"
  | "simulated"
  | "not_found"
  | "rejected"
  | "error"
  | "authorized";

/** `POST|GET /v1/nfce/{chave}/regularizacao` — `autorizada` e `protocolo` só com a prova gravada. */
export interface RegularizacaoNfce {
  chave: string;
  status: StatusRegularizacaoNfce;
  cstat?: string;
  motivo?: string | null;
  tentativas: number;
  simulada: boolean;
  autorizada?: boolean;
  protocolo?: string | null;
}

/** `PedidoNfceIn`: o pedido de NF-e mais os campos que só a NFC-e exige. */
export interface PedidoNfce extends Omit<PedidoNfe, "tipo_emissao"> {
  /** URL pública que compõe o QR Code da UF. */
  url_qrcode: string;
  /** URL pública de consulta pela chave. */
  url_consulta: string;
  /** `9` = contingência off-line; exige `assinatura_qrcode` e `contingencia` (dhCont/xJust). */
  tipo_emissao?: "1" | "9";
  assinatura_qrcode?: string | null;
}

/** `DocumentoEmitidoOut` — desfecho de CT-e/MDF-e. */
export interface DocumentoTransporte {
  chave: string;
  cstat: string;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  /** Presente quando o documento foi emitido em contingência (MDF-e tpEmis 2). */
  contingencia?: Contingencia | null;
  em_processamento?: boolean;
}

/** `EventoOut`/`EventoMDFeOut` — desfecho de evento de CT-e ou de MDF-e. */
export interface EventoTransporte {
  chave: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string;
  motivo?: string | null;
  protocolo?: string | null;
  aceito: boolean;
  duplicado?: boolean;
  /**
   * MDF-e, CT-e e CT-e OS: há protocolo e `procEventoMDFe`/`procEventoCTe` gravados. Aceite por 631 vem
   * com `false`.
   */
  comprovado?: boolean;
}

/** `CorrecaoIn` — uma linha da carta de correção de transporte. */
export interface CorrecaoTransporte {
  grupo: string;
  campo: string;
  valor: string;
  item?: number | null;
}

/** `EventoGravadoOut` — evento de CT-e OS gravado, com o desfecho. */
export interface EventoGravado {
  tipo_evento: string;
  sequencia: number;
  situacao: "registrado" | "duplicado" | "recusado" | "pendente";
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  comprovado: boolean;
}

/** `CTeOSGravadoOut` — CT-e OS gravado neste tenant. */
export interface CteOsGravado {
  chave: string;
  numero?: string | null;
  serie?: string | null;
  ambiente: string;
  situacao: "gerado" | "sem_confirmacao" | "autorizado" | "nao_autorizado" | "cancelado";
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado_em?: string | null;
  eventos: EventoGravado[];
}

export interface Opcoes {
  baseUrl?: string;
  apiKey?: string;
  /** Injetável para teste; padrão `globalThis.fetch`. */
  fetch?: typeof fetch;
}

export class ClienteNotas {
  private readonly baseUrl: string;
  private readonly apiKey: string;
  private readonly http: typeof fetch;
  /**
   * Um método por rota pública do contrato, gerado do OpenAPI (`python -m scripts.gerar_sdk_rotas`). Os métodos
   * escritos à mão desta classe continuam sendo a porta recomendada; `rotas` garante que nenhuma rota fique sem
   * chamada pelo SDK, inclusive as por modelo (`rotas.postV2PorModeloDocumentos("nfe", {...})`).
   */
  readonly rotas: Rotas;

  constructor(opcoes: Opcoes) {
    this.baseUrl = (opcoes.baseUrl ?? "http://localhost:8081").replace(/\/+$/, "");
    this.apiKey = opcoes.apiKey ?? "";
    this.http = opcoes.fetch ?? globalThis.fetch;
    this.rotas = new Rotas((metodo, caminho, opcoesRota) =>
      this.chamarRota(metodo, caminho, opcoesRota),
    );
  }

  /** Executa uma chamada de `rotas`: consulta, corpo JSON ou formulário, e a resposta pelo `Content-Type`. */
  private async chamarRota(metodo: string, caminho: string, opcoes: OpcoesRota): Promise<unknown> {
    const consulta = new URLSearchParams();
    for (const [nome, valor] of Object.entries(opcoes.consulta ?? {})) {
      if (valor !== undefined && valor !== null) {
        consulta.append(nome, String(valor));
      }
    }
    const cabecalhos: Record<string, string> = { ...this.cabecalhos(), ...(opcoes.cabecalhos ?? {}) };
    if (opcoes.idempotencyKey !== undefined) {
      cabecalhos["Idempotency-Key"] = opcoes.idempotencyKey;
    }
    let corpo: string | FormData | undefined;
    if (opcoes.formulario !== undefined) {
      const formulario = new FormData();
      for (const [nome, valor] of Object.entries(opcoes.formulario)) {
        formulario.append(nome, valor);
      }
      corpo = formulario;
    } else if (opcoes.corpo !== undefined) {
      cabecalhos["Content-Type"] = "application/json";
      corpo = JSON.stringify(opcoes.corpo);
    }
    const sufixo = consulta.toString() ? `?${consulta.toString()}` : "";
    const init: RequestInit = { method: metodo, headers: cabecalhos };
    if (corpo !== undefined) {
      init.body = corpo;
    }
    const resposta = await this.http(`${this.baseUrl}${caminho}${sufixo}`, init);
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    if (resposta.status === 204) {
      return undefined;
    }
    const tipo = resposta.headers.get("content-type") ?? "";
    if (tipo.includes("json")) {
      return resposta.json();
    }
    if (tipo.startsWith("text/") || tipo.includes("xml")) {
      return resposta.text();
    }
    return resposta.arrayBuffer();
  }

  private cabecalhos(): Record<string, string> {
    return this.apiKey ? { "X-API-Key": this.apiKey } : {};
  }

  private async pedir<T>(caminho: string, init: RequestInit = {}): Promise<T> {
    const resposta = await this.http(`${this.baseUrl}${caminho}`, {
      ...init,
      headers: { ...this.cabecalhos(), ...(init.headers as Record<string, string> | undefined) },
    });

    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    if (resposta.status === 204) {
      return undefined as T;
    }
    return (await resposta.json()) as T;
  }

  /** `POST /v1/tenants` */
  criarTenant(dados: {
    slug: string;
    nome: string;
    email_contato?: string;
    webhook_url?: string;
  }): Promise<TenantCriado> {
    return this.pedir<TenantCriado>("/v1/tenants", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(dados),
    });
  }

  /** `GET /v1/me/config-fiscal` */
  obterConfigFiscal(): Promise<ConfigFiscal> {
    return this.pedir<ConfigFiscal>("/v1/me/config-fiscal");
  }

  /** `PUT /v1/me/config-fiscal` */
  salvarConfigFiscal(config: ConfigFiscal): Promise<ConfigFiscal> {
    return this.pedir<ConfigFiscal>("/v1/me/config-fiscal", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(config),
    });
  }

  /**
   * `PUT /v1/me/aliquotas-ibscbs/{ano}` — idempotente. Ano com referência oficial devolve 409
   * `ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE`. Apuração já consolidada só muda ao reconsolidar.
   */
  definirAliquotaIbsCbs(ano: number, dados: AliquotaIbsCbsIn): Promise<AliquotaIbsCbs> {
    return this.pedir<AliquotaIbsCbs>(`/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(dados),
    });
  }

  /** `GET /v1/me/aliquotas-ibscbs/{ano}` — 404 `ALIQUOTA_INFORMADA_NAO_ENCONTRADA` sem registro. */
  aliquotaIbsCbs(ano: number): Promise<AliquotaIbsCbs> {
    return this.pedir<AliquotaIbsCbs>(`/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}`);
  }

  /** `DELETE /v1/me/aliquotas-ibscbs/{ano}` */
  removerAliquotaIbsCbs(ano: number): Promise<void> {
    return this.pedir<void>(`/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}`, {
      method: "DELETE",
    });
  }

  /** `GET /v1/me/certificados` */
  listarCertificados(): Promise<Certificado[]> {
    return this.pedir<Certificado[]>("/v1/me/certificados");
  }

  /** `POST /v1/me/certificados` (multipart) */
  enviarCertificado(arquivo: Blob, senha: string, apelido?: string): Promise<Certificado> {
    const corpo = new FormData();
    corpo.append("arquivo", arquivo);
    corpo.append("senha", senha);
    if (apelido) {
      corpo.append("apelido", apelido);
    }
    return this.pedir<Certificado>("/v1/me/certificados", { method: "POST", body: corpo });
  }

  /** `POST /v1/integracoes/dz23/vendas` — venda paga vira **NFS-e** (não NF-e). */
  registrarVendaPaga(venda: VendaDz23): Promise<unknown> {
    return this.pedir("/v1/integracoes/dz23/vendas", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(venda),
    });
  }

  /** `POST /v1/emissoes` */
  emitirNfse(emissao: Emissao): Promise<unknown> {
    return this.pedir("/v1/emissoes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(emissao),
    });
  }

  /** `GET /v1/emissoes` */
  listarEmissoes(): Promise<unknown[]> {
    return this.pedir<unknown[]>("/v1/emissoes");
  }

  /** `GET /v1/emissoes/{invoice_id}` */
  obterEmissao(invoiceId: string): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}`);
  }

  /**
   * `POST /v1/nfse/lotes-rps` — envia o lote de RPS ao município (`RecepcionarLoteRps`, assíncrono).
   *
   * O lote é tudo-ou-nada e devolve o protocolo; repetir a **mesma** `Idempotency-Key` devolve o lote que
   * já existe, sem reenviar. Só para município de rota municipal (ABRASF 2.04).
   */
  enviarLoteRps(lote: LoteRps, idempotencyKey: string): Promise<LoteRpsSituacao> {
    return this.pedir<LoteRpsSituacao>("/v1/nfse/lotes-rps", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(lote),
    });
  }

  /** `GET /v1/nfse/lotes-rps/{lote_id}` — situação gravada, sem falar com o município. */
  obterLoteRps(loteId: string): Promise<LoteRpsSituacao> {
    return this.pedir<LoteRpsSituacao>(`/v1/nfse/lotes-rps/${encodeURIComponent(loteId)}`);
  }

  /** `POST /v1/nfse/lotes-rps/{lote_id}/consultar` — uma consulta ao município por chamada (`ConsultarLoteRps`). */
  consultarLoteRps(loteId: string): Promise<LoteRpsSituacao> {
    return this.pedir<LoteRpsSituacao>(`/v1/nfse/lotes-rps/${encodeURIComponent(loteId)}/consultar`, {
      method: "POST",
    });
  }

  /** `POST /v1/emissoes/{invoice_id}/reconciliar` — consulta a DPS da emissão em `processing` e a conclui se a nota existe. */
  reconciliarEmissao(invoiceId: string): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}/reconciliar`, { method: "POST" });
  }

  /**
   * `POST /v1/emissoes/{invoice_id}/substituicao` — emite a substituta e, confirmada a troca, cancela a antiga.
   *
   * NFS-e nacional: a DPS sai com o grupo `subst` e o Sistema Nacional registra sozinho o cancelamento por
   * substituição (105102) na antiga. A substituta é uma emissão nova, idempotente por `Idempotency-Key`; resposta
   * 502 ambígua não se repete com outra chave: reconcilie a substituta em `reconciliarEmissao`.
   *
   * NFS-e municipal ABRASF 2.04: `SubstituirNfse` no município (`codigo_cancelamento` "1" a "5"); a antiga só é
   * cancelada quando o município confirma.
   */
  substituirEmissao(
    invoiceId: string,
    substituicao: SubstituicaoNfse,
    idempotencyKey: string,
  ): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}/substituicao`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(substituicao),
    });
  }

  /** `GET /v1/nfse/municipal/{prestadas|tomadas|faixa}` — leitura; `ambiente` é obrigatório nos filtros. */
  consultarNfseMunicipal(
    tipo: "prestadas" | "tomadas" | "faixa",
    filtros: Record<string, string | number>,
  ): Promise<ConsultaNfseMunicipal> {
    const parametros = new URLSearchParams(
      Object.entries(filtros).map(([chave, valor]) => [chave, String(valor)]),
    );
    return this.pedir<ConsultaNfseMunicipal>(`/v1/nfse/municipal/${tipo}?${parametros.toString()}`);
  }

  /** `POST /v1/emissoes/{invoice_id}/cancelamento` (NFS-e nacional) */
  cancelarEmissao(invoiceId: string, cancelamento: Cancelamento): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}/cancelamento`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cancelamento),
    });
  }

  /** `GET /v1/emissoes/{invoice_id}/representacao` — PDF (DANFSe). */
  async representacaoPdf(invoiceId: string): Promise<ArrayBuffer> {
    const resposta = await this.http(
      `${this.baseUrl}/v1/emissoes/${encodeURIComponent(invoiceId)}/representacao`,
      { headers: this.cabecalhos() },
    );
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }

  /** `GET /v1/tabelas/ncm?q=` — busca por código ou descrição (sem acento). */
  buscarNcm(termo: string, limite = 20): Promise<ListaNcm> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaNcm>(`/v1/tabelas/ncm?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/ncm/{codigo}` — consulta com vigência opcional. */
  consultarNcm(codigo: string, quando?: string): Promise<ItemNcm> {
    const consulta = quando ? `?quando=${encodeURIComponent(quando)}` : "";
    return this.pedir<ItemNcm>(`/v1/tabelas/ncm/${encodeURIComponent(codigo)}${consulta}`);
  }

  /** `GET /v1/tabelas/nbs?q=` */
  buscarNbs(termo: string, limite = 20): Promise<ListaNbs> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaNbs>(`/v1/tabelas/nbs?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/nbs/{codigo}` */
  consultarNbs(codigo: string): Promise<ItemNbs> {
    return this.pedir<ItemNbs>(`/v1/tabelas/nbs/${encodeURIComponent(codigo)}`);
  }

  /** `GET /v1/tabelas/cest?q=` — só CEST vigente. */
  buscarCest(termo: string, limite = 20): Promise<ListaCest> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaCest>(`/v1/tabelas/cest?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/cest/{codigo}` — inclui revogado, com a flag. */
  consultarCest(codigo: string): Promise<ItemCest[]> {
    return this.pedir<ItemCest[]>(`/v1/tabelas/cest/${encodeURIComponent(codigo)}`);
  }

  /**
   * `POST /v1/nfe/gerar` — monta e assina a NF-e e devolve o XML, **sem transmitir** (`transmitido: false`).
   *
   * Para transmitir use `emitirNfe`. Esta rota existe para quem quer o XML na mão (conferência, arquivo).
   */
  gerarNfe(pedido: PedidoNfe): Promise<NfeGerada> {
    return this.pedir<NfeGerada>("/v1/nfe/gerar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }
  /** `GET /v1/nfe/documentos` — notas do tenant, mais recentes primeiro (cursor, não offset). */
  listarDocumentos(opcoes: {
    limite?: number;
    cursor?: string;
    apenasAutorizados?: boolean;
  } = {}): Promise<ListaDocumentos> {
    const parametros = new URLSearchParams({ limite: String(opcoes.limite ?? 20) });
    if (opcoes.cursor) parametros.set("cursor", opcoes.cursor);
    if (opcoes.apenasAutorizados) parametros.set("apenas_autorizados", "true");
    return this.pedir<ListaDocumentos>(`/v1/nfe/documentos?${parametros.toString()}`);
  }

  /**
   * `POST /v1/nfe/emitir` — transmite de verdade.
   *
   * Exige chave com escopo explícito e `Idempotency-Key`. Repetir a **mesma** chave devolve o mesmo
   * documento (`ja_existia: true`), então o retry do lado do cliente é seguro apenas com a chave repetida.
   */
  emitirNfe(pedido: PedidoNfe, idempotencyKey: string): Promise<NfeEmitida> {
    return this.pedir<NfeEmitida>("/v1/nfe/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nfe/status` — situação do serviço de autorização. `cStat 107` **não** é autorização. */
  statusNfe(uf: string, ambiente: "1" | "2" = "2"): Promise<NfeStatus> {
    return this.pedir<NfeStatus>(`/v1/nfe/status?uf=${encodeURIComponent(uf)}&ambiente=${ambiente}`);
  }

  /** `GET /v1/nfe/{chave}/situacao` — o que a SEFAZ responde sobre a chave (não altera nada). */
  consultarSituacaoNfe(chave: string, uf: string): Promise<NfeSituacao> {
    return this.pedir<NfeSituacao>(
      `/v1/nfe/${encodeURIComponent(chave)}/situacao?uf=${encodeURIComponent(uf)}`,
    );
  }

  /**
   * `POST /v1/nfe/{chave}/reconciliar` — resolve documento em `SEM_CONF`.
   *
   * Use **depois** de um `AUTORIZADOR_INACESSIVEL`: consulta a chave e aplica o veredito, evitando
   * reenvio às cegas (que duplicaria).
   */
  reconciliarNfe(chave: string, uf: string): Promise<NfeReconciliacao> {
    return this.pedir<NfeReconciliacao>(
      `/v1/nfe/${encodeURIComponent(chave)}/reconciliar?uf=${encodeURIComponent(uf)}`,
      { method: "POST" },
    );
  }

  /**
   * `POST /v1/nfe/recibos/{recibo}` — desfecho do lote assíncrono (`105`).
   * `modelo` "65" consulta o recibo da NFC-e emitida com `sincrono=false`.
   */
  consultarReciboNfe(recibo: string, uf: string, modelo: "55" | "65" = "55"): Promise<NfeRecibo> {
    const sufixo = modelo === "55" ? "" : `&modelo=${modelo}`;
    return this.pedir<NfeRecibo>(
      `/v1/nfe/recibos/${encodeURIComponent(recibo)}?uf=${encodeURIComponent(uf)}${sufixo}`,
      { method: "POST" },
    );
  }

  /**
   * `POST /v1/nfe/{chave}/cancelar` — evento 110111. `cStat 573` volta como `ja_estava_registrado`; a nota só está
   * cancelada com `cancelamento_a_confirmar` falso (a consulta trouxe a prova do evento).
   */
  cancelarNfe(chave: string, justificativa: string): Promise<NfeEvento> {
    return this.pedir<NfeEvento>(`/v1/nfe/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `POST /v1/nfe/{chave}/carta-correcao` — evento 110110. */
  cartaCorrecaoNfe(chave: string, correcao: string): Promise<NfeEvento> {
    return this.pedir<NfeEvento>(`/v1/nfe/${encodeURIComponent(chave)}/carta-correcao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ correcao }),
    });
  }

  // ------------------------------------------------------------------ NFC-e

  /**
   * `POST /v1/nfce/gerar` — monta e assina a NFC-e e devolve o XML, **sem transmitir**.
   *
   * Para transmitir use `emitirNfce`. A NFC-e exige `url_qrcode` e `url_consulta` públicas.
   */
  gerarNfce(pedido: PedidoNfce): Promise<NfeGerada> {
    return this.pedir<NfeGerada>("/v1/nfce/gerar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/nfce/emitir` — transmite a NFC-e de verdade.
   *
   * Exige chave com escopo de transmissão e `Idempotency-Key`. Em contingência offline
   * (`tipo_emissao: "9"`) o pedido precisa de `assinatura_qrcode`.
   */
  emitirNfce(pedido: PedidoNfce, idempotencyKey: string): Promise<NfeEmitida> {
    return this.pedir<NfeEmitida>("/v1/nfce/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nfce/{chave}/situacao?uf=` — o que a SEFAZ responde (não altera nada). */
  consultarSituacaoNfce(chave: string, uf: string): Promise<NfeSituacao> {
    return this.pedir<NfeSituacao>(
      `/v1/nfce/${encodeURIComponent(chave)}/situacao?uf=${encodeURIComponent(uf)}`,
    );
  }

  /** `POST /v1/nfce/{chave}/reconciliar?uf=` — resolve documento sem confirmação. */
  reconciliarNfce(chave: string, uf: string): Promise<NfeReconciliacao> {
    return this.pedir<NfeReconciliacao>(
      `/v1/nfce/${encodeURIComponent(chave)}/reconciliar?uf=${encodeURIComponent(uf)}`,
      { method: "POST" },
    );
  }

  /**
   * `POST /v1/nfce/{chave}/cancelamento` — transmite o evento 110111 (desde 15/12/2026; o nome ficou).
   *
   * `registrado` e `autorizada` só com a prova gravada; 573 sem ela volta com `cancelamento_a_confirmar`.
   */
  enfileirarCancelamentoNfce(chave: string, justificativa: string): Promise<CancelamentoNfce> {
    return this.pedir<CancelamentoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa }),
      },
    );
  }

  /**
   * `POST /v1/nfce/{chave}/cancelamento-substituicao` — cancela a NFC-e por substituição (evento 110112),
   * **transmitido**. `chaveSubstituta` é a NFC-e emitida em contingência off-line para a mesma operação, já
   * autorizada (NT 2018.004). Repetir devolve o evento já registrado, sem novo envio.
   */
  cancelarNfcePorSubstituicao(
    chave: string,
    justificativa: string,
    chaveSubstituta: string,
  ): Promise<NfceCancelamentoSubstituicao> {
    return this.pedir<NfceCancelamentoSubstituicao>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento-substituicao`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa, chave_substituta: chaveSubstituta }),
      },
    );
  }

  /** `GET /v1/nfce/epec/servicos` — endereços do EPEC da NFC-e (SP) e o que falta para usá-los. */
  servicosEpecNfce(): Promise<ServicoEpecNfce[]> {
    return this.pedir<ServicoEpecNfce[]>("/v1/nfce/epec/servicos");
  }

  /** Prepara e assina localmente o evento 110111. Não transmite e não autoriza. */
  prepararCancelamentoNfce(chave: string): Promise<CancelamentoNfce> {
    return this.pedir<CancelamentoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento/preparar`,
      { method: "POST" },
    );
  }

  /** `GET /v1/nfce/{chave}/cancelamento` — o pedido e a situação real do evento 110111. */
  consultarCancelamentoNfce(chave: string): Promise<CancelamentoNfce> {
    return this.pedir<CancelamentoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento`,
    );
  }

  /**
   * `POST /v1/nfce/{chave}/cancelamento/simular` — grava retorno **sintético**.
   *
   * Nunca marca o documento como cancelado e nunca prova cancelamento fiscal.
   */
  simularCancelamentoNfce(
    chave: string,
    cstat: string,
    motivo?: string,
  ): Promise<CancelamentoNfce> {
    return this.pedir<CancelamentoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento/simular`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cstat, motivo }),
      },
    );
  }

  /** `POST /v1/nfce/{chave}/regularizacao?uf=` — regulariza agora, pelo caminho do worker (transmite). */
  regularizarNfce(chave: string, uf: string): Promise<RegularizacaoNfce> {
    return this.pedir<RegularizacaoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/regularizacao?uf=${encodeURIComponent(uf)}`,
      { method: "POST" },
    );
  }

  /** `GET /v1/nfce/{chave}/regularizacao` — estado da regularização (a linha que o worker atualiza). */
  consultarRegularizacaoNfce(chave: string): Promise<RegularizacaoNfce> {
    return this.pedir<RegularizacaoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/regularizacao`,
    );
  }

  /** `POST /v1/nfce/${chave}/recibo` — vincula o `nRec` persistido à NFC-e, sem transmissão. */
  enfileirarReciboNfce(chave: string, recibo: string): Promise<Record<string, unknown>> {
    return this.pedir<Record<string, unknown>>(
      `/v1/nfce/${encodeURIComponent(chave)}/recibo`,
      { method: "POST", body: JSON.stringify({ recibo }) },
    );
  }

  /** `GET /v1/nfce/${chave}/recibo` — estado local da consulta de recibo. */
  consultarReciboNfce(chave: string): Promise<Record<string, unknown>> {
    return this.pedir<Record<string, unknown>>(
      `/v1/nfce/${encodeURIComponent(chave)}/recibo`,
    );
  }

  /** `POST /v1/nfce/${chave}/recibo/simular` — retorno sintético, sem autorização fiscal. */
  simularReciboNfce(
    chave: string,
    cstat: string,
    motivo?: string,
  ): Promise<Record<string, unknown>> {
    return this.pedir<Record<string, unknown>>(
      `/v1/nfce/${encodeURIComponent(chave)}/recibo/simular`,
      { method: "POST", body: JSON.stringify({ cstat, motivo }) },
    );
  }

  /** `POST /v1/nfce/{chave}/regularizacao/simular` — retorno sintético, sem transmissão. */
  simularRegularizacaoNfce(
    chave: string,
    cstat: string,
    motivo?: string,
  ): Promise<RegularizacaoNfce> {
    return this.pedir<RegularizacaoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/regularizacao/simular`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cstat, motivo }),
      },
    );
  }

  // ------------------------------------------------------------ transportes

  /**
   * `POST /v1/transportes/cte/emitir` — transmite o CT-e.
   *
   * O corpo é o `CTeTransmissaoIn` do OpenAPI (CT-e + `numero`, `chave`, `ambiente`; em contingência,
   * `tipo_emissao` 2 off-line com `contingencia` (dhCont/xJust) ou 7/8 na SVC da UF; o CT-e OS também). Mantido como
   * objeto para não duplicar aqui um leiaute de dezenas de campos que muda com o schema.
   */
  emitirCte(pedido: Record<string, unknown>): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/cte/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/mdfe/emitir` — transmite o MDF-e (`MDFeTransmissaoIn`).
   *
   * Mudança não aditiva: o corpo exige `modal_rodoviario` (veículo de tração com placa, tara, tipo de rodado e
   * de carroceria e de 1 a 10 condutores; opcionais `antt`, `reboques`, `codigo_agendamento_porto`, `lacres`).
   * Mudança não aditiva: o corpo exige `tipo_emitente` ("1" prestador com `descargas[].chaves_cte`, "2" carga
   * própria com `chaves_nfe`, "3" CT-e globalizado com `chaves_nfe`); opcionais `tipo_transportador`,
   * `ufs_percurso`, `seguros` e `produto_predominante`, exigidos pelo MOC conforme o tipo.
   * MDF-e fora do leiaute volta 422 `REGRA_LEIAUTE`, sem transmitir; SOAP Fault do autorizador é 502
   * `AUTORIZADOR_RECUSOU` (não retentável).
   */
  emitirMdfe(pedido: Record<string, unknown>): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/mdfe/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/cte-simplificado/emitir` — transmite o CT-e Simplificado (modelo 57, tpCTe 5 ou 6).
   *
   * O corpo é o `CTeSimplificadoTransmissaoIn` do OpenAPI. Depois de emitido é um CT-e: consulta, eventos e DACTE
   * são os do CT-e.
   */
  emitirCteSimplificado(pedido: Record<string, unknown>): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/cte-simplificado/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/cte-simplificado` — XML do CT-e Simplificado (`CTeSimp`) assinado, sem transmitir.
   *
   * O corpo é o `CTeSimplificadoIn` do OpenAPI.
   */
  async gerarCteSimplificado(pedido: Record<string, unknown>): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/cte-simplificado`, {
      method: "POST",
      headers: { ...this.cabecalhos(), "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.text();
  }

  /**
   * `POST /v1/transportes/cte-os/emitir` — transmite o CT-e OS (modelo 67).
   *
   * O corpo é o `CTeOSTransmissaoIn` do OpenAPI.
   */
  emitirCteOs(pedido: Record<string, unknown>): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/cte-os/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/cte-os` — XML do CT-e OS (modelo 67) assinado, sem transmitir.
   *
   * O corpo é o `CTeOSIn` do OpenAPI.
   */
  async gerarCteOs(pedido: Record<string, unknown>): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/cte-os`, {
      method: "POST",
      headers: { ...this.cabecalhos(), "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.text();
  }

  /** `GET /v1/transportes/cte-os/{chave}` — situação do CT-e OS gravado neste tenant, com os eventos. */
  obterCteOs(chave: string): Promise<CteOsGravado> {
    return this.pedir<CteOsGravado>(`/v1/transportes/cte-os/${encodeURIComponent(chave)}`);
  }

  /**
   * `GET /v1/transportes/cte-os/{chave}/xml` — XML guardado do CT-e OS: o `cteOSProc` quando autorizado,
   * o CT-e OS assinado quando não.
   */
  async xmlCteOs(chave: string): Promise<string> {
    const resposta = await this.http(
      `${this.baseUrl}/v1/transportes/cte-os/${encodeURIComponent(chave)}/xml`,
      { headers: this.cabecalhos() },
    );
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.text();
  }

  /** `POST /v1/transportes/cte-os/{chave}/cancelar` — evento 110111 (cancelamento do CT-e OS). */
  cancelarCteOs(
    chave: string,
    justificativa: string,
    ambiente?: "homologacao" | "producao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa, ambiente }),
      },
    );
  }

  /** `POST /v1/transportes/cte-os/{chave}/carta-correcao` — evento 110110 (carta de correção do CT-e OS). */
  cartaCorrecaoCteOs(
    chave: string,
    correcoes: CorrecaoTransporte[],
    ambiente?: "homologacao" | "producao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/carta-correcao`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ correcoes, ambiente }),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/cancelar` — evento de cancelamento do CT-e. */
  cancelarCte(
    chave: string,
    justificativa: string,
    ambiente: "homologacao" | "producao" = "homologacao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa, ambiente }),
      },
    );
  }

  /**
   * `POST /v1/transportes/cte/{chave}/carta-correcao` — evento 110110 (carta de correção do CT-e).
   * Cada correção é um objeto `CorrecaoIn` (`grupo`, `campo`, `valor`, `item?`), como no CT-e OS.
   */
  cartaCorrecaoCte(
    chave: string,
    correcoes: CorrecaoTransporte[],
    ambiente: "homologacao" | "producao" = "homologacao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/carta-correcao`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ correcoes, ambiente }),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/registro-multimodal` — evento 110160 (`RegistroMultimodalIn`: `registro`, `documento?`, `ambiente?`). */
  registroMultimodalCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/registro-multimodal`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/comprovante-entrega` — evento 110180 (`ComprovanteEntregaIn`; a imagem vai em Base64 e só serve ao hash). */
  comprovanteEntregaCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/comprovante-entrega`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar` — evento 110181. */
  cancelarComprovanteEntregaCte(
    chave: string,
    protocoloComprovante: string,
    ambiente?: "homologacao" | "producao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/comprovante-entrega/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ protocolo_comprovante: protocoloComprovante, ambiente }),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/insucesso-entrega` — evento 110190 (`InsucessoEntregaIn`). */
  insucessoEntregaCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/insucesso-entrega`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar` — evento 110191. */
  cancelarInsucessoEntregaCte(
    chave: string,
    protocoloInsucesso: string,
    ambiente?: "homologacao" | "producao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/insucesso-entrega/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ protocolo_insucesso: protocoloInsucesso, ambiente }),
      },
    );
  }

  /** `POST /v1/transportes/cte-os/{chave}/gtv` — evento 110170 (`GTVIn`: `guias`, `ambiente?`). */
  gtvCteOs(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/gtv`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/desacordo` — evento 610110 do tomador sobre CT-e recebido (`DesacordoIn`: `observacao`, `ambiente?`). */
  desacordoCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/desacordo`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/desacordo/cancelar` — evento 610111 (`protocolo_desacordo`). */
  cancelarDesacordoCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/desacordo/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte-os/{chave}/desacordo` — evento 610110 sobre CT-e OS recebido. */
  desacordoCteOs(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/desacordo`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte-os/{chave}/desacordo/cancelar` — evento 610111 sobre CT-e OS recebido. */
  cancelarDesacordoCteOs(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/desacordo/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/pagamento-operacao` — evento 110116 (`PagamentoOperacaoMDFeIn`). */
  pagamentoOperacaoMdfe(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/pagamento-operacao`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/alteracao-pagamento` — evento 110118 (`AlteracaoPagamentoMDFeIn`). */
  alteracaoPagamentoMdfe(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/alteracao-pagamento`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/confirmacao-servico` — evento 110117 do contratante sobre MDF-e recebido. */
  confirmacaoServicoMdfe(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/confirmacao-servico`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/cancelar` — evento 110111 (cancelamento do MDF-e). */
  cancelarMdfe(chave: string, justificativa: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa }),
      },
    );
  }

  /**
   * `POST /v1/transportes/mdfe/{chave}/encerrar` — evento 110112 (encerramento do MDF-e).
   * `dataEncerramento` é `AAAA-MM-DD`; omitida, a API usa o dia corrente em Brasília.
   */
  encerrarMdfe(
    chave: string,
    municipioIbge: string,
    dataEncerramento?: string,
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/encerrar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          municipio_ibge: municipioIbge,
          ...(dataEncerramento ? { data_encerramento: dataEncerramento } : {}),
        }),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/condutores` — evento 110114 (inclusão de condutor). */
  incluirCondutorMdfe(chave: string, nome: string, cpf: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/condutores`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nome, cpf }),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/dfe` — evento 110115 (`InclusaoDFeMDFeIn`). */
  incluirDfeMdfe(chave: string, pedido: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/dfe`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(pedido),
      },
    );
  }

  /**
   * `GET /v1/transportes/mdfe/nao-encerrados?uf=&ambiente=&cnpj=` — MDF-e do emitente ainda não
   * encerrados no autorizador (`MDFeConsNaoEnc`). `cnpj` omitido vale o do certificado ativo.
   */
  naoEncerradosMdfe(
    uf: string,
    ambiente: "1" | "2" = "2",
    cnpj?: string,
  ): Promise<{
    cnpj: string;
    ambiente: string;
    cstat: string;
    motivo: string | null;
    uf_atendimento: string | null;
    situacao: "localizados" | "nenhum" | "rejeitado";
    nao_encerrados: Array<{ chave: string; protocolo: string }>;
  }> {
    const parametros = new URLSearchParams({ uf, ambiente, ...(cnpj ? { cnpj } : {}) });
    return this.pedir(`/v1/transportes/mdfe/nao-encerrados?${parametros.toString()}`);
  }

  /**
   * `POST /v1/transportes/mdfe/distribuicao/consultar` — um lote da distribuição DF-e do MDF-e.
   *
   * Sem `nsu`, continua do último NSU gravado (`distNSU`); com `nsu`, fecha uma lacuna (`consNSU`).
   * Espera mandada pelo autorizador volta como `DISTRIBUICAO_EM_ESPERA` (429), com `proxima_consulta_em`.
   */
  consultarDistribuicaoMdfe(pedido: {
    uf: string;
    ambiente?: "1" | "2";
    cnpj?: string;
    nsu?: string;
  }): Promise<{
    cnpj: string;
    ambiente: string;
    modo: "distNSU" | "consNSU";
    cstat: string;
    motivo: string | null;
    ultimo_nsu: string;
    max_nsu: string;
    documentos_gravados: number;
    documentos_repetidos: number;
    lacunas: string[];
    proxima_consulta_em: string | null;
    motivo_espera: string | null;
    deve_continuar: boolean;
  }> {
    return this.pedir("/v1/transportes/mdfe/distribuicao/consultar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/transportes/mdfe/distribuicao/recebidos` — MDF-e e eventos recebidos, do NSU mais recente. */
  recebidosDistribuicaoMdfe(
    filtro: { ambiente?: "1" | "2"; cnpj?: string; limite?: number } = {},
  ): Promise<{ total: number; documentos: Array<Record<string, unknown>> }> {
    const parametros = new URLSearchParams({ limite: String(filtro.limite ?? 20) });
    if (filtro.ambiente) parametros.set("ambiente", filtro.ambiente);
    if (filtro.cnpj) parametros.set("cnpj", filtro.cnpj);
    return this.pedir(`/v1/transportes/mdfe/distribuicao/recebidos?${parametros.toString()}`);
  }

  /** `GET /v1/transportes/mdfe/distribuicao/controle` — último NSU, lacunas e espera por interessado. */
  controleDistribuicaoMdfe(ambiente?: "1" | "2"): Promise<{
    controles: Array<{
      cnpj: string;
      ambiente: string;
      ultimo_nsu: string;
      max_nsu: string;
      lacunas: string[];
      proxima_consulta_em: string | null;
      motivo_espera: string | null;
      ultimo_cstat: string | null;
    }>;
  }> {
    const sufixo = ambiente ? `?ambiente=${ambiente}` : "";
    return this.pedir(`/v1/transportes/mdfe/distribuicao/controle${sufixo}`);
  }

  /** `GET /v1/transportes/status?documento=&uf=&ambiente=` — situação do serviço por UF. */
  statusTransporte(
    documento: "cte" | "mdfe",
    uf: string,
    ambiente: "1" | "2" = "2",
  ): Promise<Record<string, unknown>> {
    const parametros = new URLSearchParams({ documento, uf, ambiente });
    return this.pedir<Record<string, unknown>>(
      `/v1/transportes/status?${parametros.toString()}`,
    );
  }

  /** `GET /v1/erros` — catálogo com causa e ação, opcionalmente filtrado por origem. */
  catalogoErros(origem?: string): Promise<ErroCatalogo[]> {
    const sufixo = origem ? `?origem=${encodeURIComponent(origem)}` : "";
    return this.pedir<ErroCatalogo[]>(`/v1/erros${sufixo}`);
  }

  /** `GET /v1/erros/{codigo}` — detalhe de um código do catálogo. */
  erro(codigo: string): Promise<ErroCatalogo> {
    return this.pedir<ErroCatalogo>(`/v1/erros/${encodeURIComponent(codigo)}`);
  }

  /**
   * `GET /v1/cadastro/credenciamento/{uf}` — passo a passo da UF para um documento.
   *
   * `conferido: false` significa roteiro **genérico**: a tela deve avisar. `exige_acao_da_software_house`
   * (PR, SC e PA) significa que a ação é da software house, não do cliente.
   */
  roteiroCredenciamento(uf: string, documento = "55"): Promise<RoteiroCredenciamento> {
    return this.pedir<RoteiroCredenciamento>(
      `/v1/cadastro/credenciamento/${encodeURIComponent(uf)}?documento=${documento}`,
    );
  }

  /** `GET /v1/cadastro/credenciamento` — UFs com roteiro próprio e estado de cada uma. */
  async ufsCredenciamento(): Promise<Array<{ uf: string; status: string; exige_acao_da_software_house: boolean; documentos: string[] }>> {
    return this.pedir(`/v1/cadastro/credenciamento`);
  }

  /** `GET /v1/cadastro/nfse/cobertura` — quantos municípios o padrão nacional atende. */
  coberturaNfse(): Promise<{ total: number; atendidos_padrao_nacional: number; dependem_de_driver_municipal: number }> {
    return this.pedir("/v1/cadastro/nfse/cobertura");
  }

  /** `GET /v1/cadastro/nfse/municipios` — municípios da UF, priorizados por adesão e população. */
  municipiosNfse(uf: string, limite = 50): Promise<MunicipioNfse[]> {
    return this.pedir<MunicipioNfse[]>(
      `/v1/cadastro/nfse/municipios?uf=${encodeURIComponent(uf)}&limite=${limite}`,
    );
  }

  /**
   * `POST /v1/nfe/dfe/consultar` — consulta o Ambiente Nacional e grava o que voltou.
   *
   * Informe **um** modo: `ult_nsu`, `nsu` ou `chave`. `consumo_indevido` verdadeiro significa **não repetir
   * agora**.
   */
  consultarDfe(pedido: {
    ult_nsu?: string;
    nsu?: string;
    chave?: string;
    ambiente?: "1" | "2";
  }): Promise<{
    cstat: string;
    motivo: string | null;
    ultimo_nsu: string;
    max_nsu: string;
    documentos_gravados: number;
    documentos_repetidos: number;
    lacunas: string[];
    lacunas_total: number;
    lacunas_truncadas: boolean;
    consumo_indevido: boolean;
    deve_continuar: boolean;
  }> {
    return this.pedir("/v1/nfe/dfe/consultar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/nfe/{chave}/manifestar` — manifestação do destinatário.
   *
   * `210200` confirmação, `210210` **ciência**, `210220` desconhecimento, `210240` não realizada. `justificativa`
   * é obrigatória só nos dois últimos.
   */
  manifestar(
    chave: string,
    pedido: { tipo: "210200" | "210210" | "210220" | "210240"; justificativa?: string; ambiente?: "1" | "2" },
  ): Promise<ManifestacaoRegistrada> {
    return this.pedir<ManifestacaoRegistrada>(`/v1/nfe/${chave}/manifestar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/nfe/{chave}/eventos-rtc` — evento da reforma (IBS/CBS) na nota já emitida.
   *
   * `112110` efetivo pagamento, `112120` importação ALC/ZFM, `112130` perecimento no transporte,
   * `112140` fornecimento não realizado, `112150` nova previsão de entrega.
   */
  eventoRtc(
    chave: string,
    pedido: {
      tipo: "112110" | "112120" | "112130" | "112140" | "112150";
      numero_item?: string;
      quantidade?: string;
      unidade?: string;
      valor_ibs?: string;
      valor_cbs?: string;
      valor_ibs_estorno?: string;
      valor_cbs_estorno?: string;
      ind_quitacao?: string;
      data_previsao_entrega?: string;
      ambiente?: "1" | "2";
    },
  ): Promise<EventoRtcRegistrado> {
    return this.pedir<EventoRtcRegistrado>(
      `/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc`,
      {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nfe/{chave}/eventos-rtc` — histórico dos eventos da reforma registrados. */
  eventosRtc(chave: string): Promise<{
    chave: string;
    eventos: Array<{
      chave: string;
      tipo_evento: string;
      sequencia: number;
      cstat: string;
      motivo: string | null;
      protocolo: string | null;
      registrado_em: string;
    }>;
  }> {
    return this.pedir(`/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc`);
  }

  /** `GET /v1/nfe/{chave}/manifestacoes` — histórico do que já foi registrado. */
  manifestacoes(chave: string): Promise<{
    chave: string;
    manifestacoes: Array<{
      chave: string;
      tipo_evento: string;
      sequencia: number;
      cstat: string;
      motivo: string | null;
      protocolo: string | null;
      registrada_em: string;
    }>;
  }> {
    return this.pedir(`/v1/nfe/${chave}/manifestacoes`);
  }

  /**
   * `GET /v1/nfe/dfe/recebidos` — documentos recebidos por distribuição DF-e.
   *
   * O `xml` volta **descomprimido**; `schema` diz se é resumo, nota inteira ou evento.
   */
  recebidosDfe(limite = 20): Promise<{ total: number; documentos: DocumentoRecebido[] }> {
    return this.pedir(`/v1/nfe/dfe/recebidos?limite=${limite}`);
  }

  /**
   * `GET /v1/nfe/dfe/controle` — último NSU e **lacunas** a fechar antes de confiar na lista.
   */
  controleDfe(): Promise<{
    ultimo_nsu: string;
    max_nsu: string;
    lacunas: string[];
    lacunas_total: number;
    lacunas_truncadas: boolean;
  }> {
    return this.pedir("/v1/nfe/dfe/controle");
  }

  /**
   * `POST /v1/tributario/simular` — prévia item a item com memória, antes de emitir.
   *
   * As alíquotas são **informadas por você**: o motor não define alíquota.
   */
  simularDocumento(pedido: {
    itens: Array<{
      descricao?: string;
      quantidade: string | number;
      valor_unitario: string | number;
      base?: string | number;
    }>;
    tributos: Array<{ tributo: string; aliquota: string | number }>;
  }): Promise<SimulacaoDocumento> {
    return this.pedir<SimulacaoDocumento>("/v1/tributario/simular", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/tributario/simples/previa` — Simples Nacional pela tabela oficial da LC 123.
   *
   * Valores em texto decimal. Combinação sem regra extraída volta 422 `SIMPLES_NAO_SUPORTADO` (com
   * `motivo` e `fonte_faltante`); competência fora da tabela, `SIMPLES_SEM_TABELA_VIGENTE`.
   */
  previaSimples(pedido: {
    anexo: string;
    competencia: string;
    rbt12: string;
    receita_mes: string;
  }): Promise<PreviaSimples> {
    return this.pedir<PreviaSimples>("/v1/tributario/simples/previa", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/tributario/regime/calcular` — tributos do item por regime (Presumido, Real, Simples e MEI).
   *
   * Valores e alíquotas em texto decimal (alíquota em percentual: `"18"` = 18%). Cada tributo volta
   * `calculado` (base, alíquota, valor, fundamento, passos e fontes com sha256), `pendente` (com `motivo`
   * e `fonte_faltante`) ou `nao_aplicavel` (com o dispositivo), nunca zero no lugar do dado que falta.
   * `grupos_nfe` traz os grupos do item no formato do pedido `/v2` (inclusive ICMSSN201/202 e IBSCBS).
   * O que o Simples ou o MEI recolhe no DAS volta 422 `TRIBUTO_NAO_SUPORTADO`.
   */
  calcularPorRegime(pedido: Record<string, unknown>): Promise<CalculoPorRegime> {
    return this.pedir<CalculoPorRegime>("/v1/tributario/regime/calcular", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/tributario/calcular` — aritmética com memória de cálculo.
   *
   * `aliquota` é **percentual**: `18` = 18%. A resposta traz `modo` e `fonte_*`.
   */
  calcularTributo(pedido: {
    tributo: string;
    base: string | number;
    aliquota: string | number;
  }): Promise<CalculoTributo> {
    return this.pedir<CalculoTributo>("/v1/tributario/calcular", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tributo: pedido.tributo,
        base: String(pedido.base),
        aliquota: String(pedido.aliquota),
      }),
    });
  }

  /** `GET /v1/tributario/codigos/{grupo}` — códigos oficiais do grupo. */
  codigosFiscais(grupo: string, tag = "CST"): Promise<{ tag: string; grupo: string; codigos: string[] }> {
    return this.pedir(`/v1/tributario/codigos/${encodeURIComponent(grupo)}?tag=${tag}`);
  }

  /** `GET /v1/tributario/grupos` — grupos de código disponíveis (lista). */
  gruposFiscais(tag = "CST"): Promise<string[]> {
    return this.pedir<string[]>(`/v1/tributario/grupos?tag=${tag}`);
  }

  /** `POST /v1/nfe/inutilizacao` — inutiliza faixa de numeração. `cStat 102` = homologada. */
  inutilizarNumeracao(pedido: {
    uf: string;
    ano: string;
    serie: number;
    numero_inicial: number;
    numero_final: number;
    justificativa: string;
    modelo?: string;
    ambiente?: "homologacao" | "producao";
  }): Promise<NfeInutilizacao> {
    return this.pedir<NfeInutilizacao>("/v1/nfe/inutilizacao", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `GET /v1/transportes/consulta` — consulta por chave de CT-e/MDF-e e reconcilia o documento.
   */
  consultarTransporte(
    documento: "cte" | "cteos" | "mdfe",
    chave: string,
    uf: string,
    ambiente = "2",
  ): Promise<Record<string, unknown>> {
    const query = new URLSearchParams({ documento, chave, uf, ambiente });
    return this.pedir<Record<string, unknown>>(
      `/v1/transportes/consulta?${query.toString()}`,
    );
  }

  /**
   * `POST /v1/transportes/cte` — gera o CT-e (DACTE) em PDF, sem transmitir.
   *
   * O corpo é o `CTeIn` do OpenAPI.
   */
  async gerarCte(pedido: Record<string, unknown>): Promise<ArrayBuffer> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/cte`, {
      method: "POST",
      headers: { ...this.cabecalhos(), "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }

  /** `POST /v1/transportes/mdfe` — gera o MDF-e (DAMDFE) em PDF, sem transmitir. */
  async gerarMdfe(pedido: Record<string, unknown>): Promise<ArrayBuffer> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/mdfe`, {
      method: "POST",
      headers: { ...this.cabecalhos(), "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }

  /** `GET /v1/contingencia` — documentos em contingência, com prazo e situação. */
  listarContingencias(
    filtro: { status?: Contingencia["status"]; modelo?: "55" | "57" | "58" | "65" | "67" } = {},
  ): Promise<Contingencia[]> {
    const parametros = new URLSearchParams();
    if (filtro.status) parametros.set("status", filtro.status);
    if (filtro.modelo) parametros.set("modelo", filtro.modelo);
    const sufixo = parametros.toString() ? `?${parametros.toString()}` : "";
    return this.pedir<Contingencia[]>(`/v1/contingencia${sufixo}`);
  }

  /** `GET /v1/contingencia/{chave}`. */
  consultarContingencia(chave: string): Promise<Contingencia> {
    return this.pedir<Contingencia>(`/v1/contingencia/${encodeURIComponent(chave)}`);
  }

  /**
   * `POST /v1/contingencia/{chave}/transmitir` — envia ao autorizador normal o documento emitido sem
   * autorização (NFC-e off-line, NF-e EPEC, MDF-e off-line), com a mesma chave. Repetir é seguro.
   */
  transmitirContingencia(chave: string): Promise<TransmissaoContingencia> {
    return this.pedir<TransmissaoContingencia>(
      `/v1/contingencia/${encodeURIComponent(chave)}/transmitir`,
      { method: "POST" },
    );
  }

  /** `POST /v1/contingencia/{chave}/epec` — (re)envia o EPEC da NF-e ao Ambiente Nacional. */
  reenviarEpec(chave: string): Promise<Contingencia> {
    return this.pedir<Contingencia>(`/v1/contingencia/${encodeURIComponent(chave)}/epec`, {
      method: "POST",
    });
  }

  /** `GET /v1/contingencia/{chave}/representacao` — DANFE/DANFE NFC-e/DACTE/DACTE OS/DAMDFE em contingência. */
  async representacaoContingencia(
    chave: string,
    via: "consumidor" | "estabelecimento" = "consumidor",
  ): Promise<ArrayBuffer> {
    const resposta = await this.http(
      `${this.baseUrl}/v1/contingencia/${encodeURIComponent(chave)}/representacao?via=${via}`,
      { headers: this.cabecalhos() },
    );
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }

  /** `GET /v1/nfe/{chave}/danfe` — PDF do DANFE; só documento autorizado. */
  async danfeNfe(chave: string): Promise<ArrayBuffer> {
    const resposta = await this.http(`${this.baseUrl}/v1/nfe/${encodeURIComponent(chave)}/danfe`, {
      headers: this.cabecalhos(),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }

  /**
   * `POST /v2/recebidos/sincronizar` — um lote da distribuição DF-e (NF-e, MDF-e ou CT-e): `distNSU` a partir do
   * controle, ou `nsu` (consNSU) de uma lacuna. Na espera de uma hora gravada (NT 2014.002 e NT MDF-e 2015.002,
   * §3.5; NT CT-e 2015.002, §2.5) vem 429 `DISTRIBUICAO_EM_ESPERA` com `proxima_consulta_em`, sem consultar o
   * Ambiente Nacional. Com `modelo: "cte"`, `uf_autor` é obrigatória (o pedido do CT-e exige `cUFAutor`); nos
   * outros modelos ela é recusada (422 `PEDIDO_INVALIDO`).
   */
  sincronizarRecebidos(
    pedido: {
      modelo?: ModeloRecebido;
      ambiente?: AmbienteRecebido;
      interessado?: string;
      nsu?: string;
      uf_autor?: UfAutor;
    } = {},
  ): Promise<SincronizacaoRecebidos> {
    return this.pedir<SincronizacaoRecebidos>("/v2/recebidos/sincronizar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v2/vendas` — registra a venda; a regra da empresa (`PUT /v1/me/regras-documento`) decide NF-e, NFC-e ou
   * NFS-e e quando emitir. Idempotente pela `referencia` (vai também no `Idempotency-Key`): repetir devolve a mesma
   * venda; corpo diferente é 409 `IDEMPOTENCIA_CONFLITO`.
   */
  registrarVenda(venda: { referencia: string } & Record<string, unknown>): Promise<Venda> {
    return this.pedir<Venda>("/v2/vendas", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": venda.referencia },
      body: JSON.stringify(venda),
    });
  }

  /** `POST /v2/vendas/{referencia}/pagamento-confirmado` — gatilho de emissão; repetir não emite de novo. */
  confirmarPagamento(referencia: string): Promise<Venda> {
    return this.pedir<Venda>(`/v2/vendas/${encodeURIComponent(referencia)}/pagamento-confirmado`, {
      method: "POST",
    });
  }

  /** `GET /v2/vendas/{referencia}` — a venda, a regra que decidiu e o estado do documento. */
  venda(referencia: string): Promise<Venda> {
    return this.pedir<Venda>(`/v2/vendas/${encodeURIComponent(referencia)}`);
  }

  /** `GET /v2/preflight` — o que falta para emitir; `pronto` é falso se algum item bloqueia. */
  preflight(consulta: {
    modelo: "nfe" | "nfce" | "nfse";
    ambiente: "simulacao" | "homologacao" | "producao";
    cnpj: string;
    uf?: string;
    municipio?: string;
    serie?: number;
  }): Promise<{
    modelo: string;
    ambiente: string;
    cnpj: string;
    uf: string;
    municipio: string | null;
    pronto: boolean;
    itens: ItemPreflight[];
  }> {
    const parametros = new URLSearchParams();
    for (const [nome, valor] of Object.entries(consulta)) {
      if (valor !== undefined) parametros.set(nome, String(valor));
    }
    return this.pedir(`/v2/preflight?${parametros.toString()}`);
  }

  /** `GET /v2/recebidos` — um item por chave, em ordem de NSU; siga `proximo_cursor` até `null`. */
  recebidos(
    filtros: {
      modelo?: ModeloRecebido;
      cursor?: string;
      limite?: number;
      ambiente?: AmbienteRecebido;
      interessado?: string;
      emitente?: string;
      situacao?: Recebido["situacao"];
      manifestacao?: ManifestacaoRecebido | "nenhuma";
      tipo?: Recebido["tipo"];
      emitido_de?: string;
      emitido_ate?: string;
    } = {},
  ): Promise<{
    itens: Recebido[];
    proximo_cursor: string | null;
    lacunas: Array<{ interessado: string; ambiente: AmbienteRecebido; nsu: string }>;
    completo: boolean;
  }> {
    const parametros = new URLSearchParams();
    for (const [nome, valor] of Object.entries(filtros)) {
      if (valor !== undefined) parametros.set(nome, String(valor));
    }
    const sufixo = parametros.toString() ? `?${parametros.toString()}` : "";
    return this.pedir(`/v2/recebidos${sufixo}`);
  }

  /** `GET /v2/recebidos/controle` — último NSU, maior NSU, lacunas e espera por interessado e ambiente. */
  controleRecebidos(filtros: { modelo?: ModeloRecebido } & EscopoRecebido = {}): Promise<{
    controles: Array<{
      interessado: string;
      ambiente: AmbienteRecebido;
      ultimo_nsu: string;
      max_nsu: string;
      lacunas: string[];
      proxima_consulta_em: string | null;
      motivo_espera: "sem_documentos" | "consumo_indevido" | null;
      ultimo_cstat: string | null;
      completo: boolean;
    }>;
  }> {
    const parametros = new URLSearchParams(filtros as Record<string, string>);
    const sufixo = parametros.toString() ? `?${parametros.toString()}` : "";
    return this.pedir(`/v2/recebidos/controle${sufixo}`);
  }

  /** `GET /v2/recebidos/{chave}` — detalhe estruturado com os eventos distribuídos. */
  recebido(chave: string, escopo: EscopoRecebido = {}): Promise<RecebidoDetalhe> {
    const sufixo = this.escopoRecebido(escopo);
    return this.pedir<RecebidoDetalhe>(`/v2/recebidos/${encodeURIComponent(chave)}${sufixo}`);
  }

  /**
   * `GET /v2/recebidos/{chave}/xml` — `nfeProc`/`mdfeProc`/`cteProc`/`cteOSProc` recebido; só resumo é 409
   * `RECEBIDO_SEM_XML_COMPLETO`.
   */
  async xmlRecebido(chave: string, escopo: EscopoRecebido = {}): Promise<string> {
    const caminho = `/v2/recebidos/${encodeURIComponent(chave)}/xml${this.escopoRecebido(escopo)}`;
    const resposta = await this.obterBruto(caminho);
    return resposta.text();
  }

  /**
   * `GET /v2/recebidos/{chave}/pdf` — DANFE, DAMDFE, DACTE ou DACTE OS (pelo modelo da chave) do recebido completo;
   * só resumo é 409, nunca PDF em branco.
   */
  async pdfRecebido(
    chave: string,
    opcoes: EscopoRecebido & { formato?: "a4" | "simplificado" } = {},
  ): Promise<ArrayBuffer> {
    const caminho = `/v2/recebidos/${encodeURIComponent(chave)}/pdf${this.escopoRecebido(opcoes)}`;
    const resposta = await this.obterBruto(caminho);
    return resposta.arrayBuffer();
  }

  /**
   * `POST /v2/recebidos/{chave}/manifestacao` — ciência, confirmação, desconhecimento ou não realizada (estes
   * dois exigem `justificativa` de 15 a 255). A mesma manifestação repetida não é transmitida de novo.
   */
  manifestarRecebido(
    chave: string,
    pedido: { tipo: ManifestacaoRecebido; justificativa?: string },
    escopo: EscopoRecebido = {},
  ): Promise<{
    chave: string;
    tipo: ManifestacaoRecebido;
    tipo_evento: string;
    descricao: string;
    sequencia: number;
    cstat: string;
    motivo: string | null;
    protocolo: string | null;
    registrada_em: string;
    ja_estava_registrada: boolean;
    documento: Recebido;
  }> {
    const sufixo = this.escopoRecebido(escopo);
    return this.pedir(`/v2/recebidos/${encodeURIComponent(chave)}/manifestacao${sufixo}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/exportacoes` — pede o ZIP de XML do período (processado pelo worker). Pedido igual já vigente devolve o
   * mesmo pedido. Com a credencial do acesso delegado (contador), só o que a delegação cobre.
   */
  solicitarExportacao(pedido: PedidoExportacao): Promise<Exportacao> {
    return this.pedir<Exportacao>("/v1/exportacoes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/exportacoes` — pedidos que esta credencial alcança. */
  exportacoes(limite = 50): Promise<Exportacao[]> {
    return this.pedir<Exportacao[]>(`/v1/exportacoes?limite=${limite}`);
  }

  /** `GET /v1/exportacoes/{id}` — estado, progresso, contagem e arquivo. */
  exportacao(exportacaoId: string): Promise<Exportacao> {
    return this.pedir<Exportacao>(`/v1/exportacoes/${encodeURIComponent(exportacaoId)}`);
  }

  /** `DELETE /v1/exportacoes/{id}` — cancela e apaga a cópia gerada; o XML fiscal não é tocado. */
  cancelarExportacao(exportacaoId: string): Promise<Exportacao> {
    return this.pedir<Exportacao>(`/v1/exportacoes/${encodeURIComponent(exportacaoId)}`, {
      method: "DELETE",
    });
  }

  /**
   * `GET /v1/exportacoes/{id}/arquivo` — o ZIP (XML byte a byte e `manifesto.json` com SHA-256 de cada um). Confira
   * o cabeçalho `X-Arquivo-SHA256`; vencido é 410 `EXPORTACAO_EXPIRADA`.
   */
  async baixarExportacao(exportacaoId: string): Promise<ArrayBuffer> {
    const resposta = await this.obterBruto(
      `/v1/exportacoes/${encodeURIComponent(exportacaoId)}/arquivo`,
    );
    return resposta.arrayBuffer();
  }

  private escopoRecebido(escopo: EscopoRecebido & { formato?: string }): string {
    const parametros = new URLSearchParams(escopo as Record<string, string>);
    return parametros.toString() ? `?${parametros.toString()}` : "";
  }

  private async obterBruto(caminho: string): Promise<Response> {
    const resposta = await this.http(`${this.baseUrl}${caminho}`, { headers: this.cabecalhos() });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta;
  }
}

// <rotas-geradas> (python -m scripts.gerar_sdk_rotas; não edite à mão)

/** Opções de uma chamada por `ClienteNotas.rotas`. Só preencha o que a rota aceita. */
export interface OpcoesRota {
  /** Parâmetros de consulta; `undefined` e `null` ficam de fora. */
  consulta?: Record<string, string | number | boolean | null | undefined>;
  /** Corpo JSON. */
  corpo?: unknown;
  /** Corpo `multipart/form-data` (upload de certificado, XML de lote ou de representação). */
  formulario?: Record<string, string | Blob>;
  /** `Idempotency-Key`: repetir a mesma chave é o único retry seguro de emissão. */
  idempotencyKey?: string;
  cabecalhos?: Record<string, string>;
}

/** Executa a chamada; implementado por `ClienteNotas`. */
export type ChamarRota = (metodo: string, caminho: string, opcoes: OpcoesRota) => Promise<unknown>;

/**
 * 240 rotas públicas do contrato, uma por método. GERADO a partir do `openapi.json`.
 *
 * Devolve o JSON decodificado, o texto (XML, Markdown), um `ArrayBuffer` (PDF) ou `undefined` (204), e
 * lança `ErroApi` com o `codigo` estável quando a API recusa.
 */
export class Rotas {
  readonly #chamar: ChamarRota;

  constructor(chamar: ChamarRota) {
    this.#chamar = chamar;
  }

  /** `GET /api.md` — Referência completa da API em Markdown, gerada do OpenAPI */
  getApiMd(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/api.md`, opcoes);
  }

  /** `GET /health` — Readiness: banco e Redis respondem */
  getHealth(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/health`, opcoes);
  }

  /** `GET /health/live` — Liveness: o processo está de pé */
  getHealthLive(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/health/live`, opcoes);
  }

  /** `GET /llms.txt` — Índice da API para agentes (llms.txt), gerado do OpenAPI */
  getLlmsTxt(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/llms.txt`, opcoes);
  }

  /** `GET /v1/apuracoes` — Lista as apurações do tenant */
  getV1Apuracoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/apuracoes`, opcoes);
  }

  /** `POST /v1/apuracoes` — Consolida a competência (só documentos autorizados) */
  postV1Apuracoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/apuracoes`, opcoes);
  }

  /** `GET /v1/apuracoes/{apuracao_id}` — Detalhe da apuração, com avisos e alíquota usada */
  getV1ApuracoesPorApuracaoId(apuracao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/apuracoes/${encodeURIComponent(apuracao_id)}`, opcoes);
  }

  /** `POST /v1/apuracoes/{apuracao_id}/guia` — Gera a guia **simulada** da apuração (recusada em produção) */
  postV1ApuracoesPorApuracaoIdGuia(apuracao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/apuracoes/${encodeURIComponent(apuracao_id)}/guia`, opcoes);
  }

  /** `GET /v1/cadastro/credenciamento` — Lista as UFs com roteiro próprio e o estado de cada uma */
  getV1CadastroCredenciamento(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/cadastro/credenciamento`, opcoes);
  }

  /** `GET /v1/cadastro/credenciamento/{uf}` — Passo a passo de credenciamento da UF para um documento */
  getV1CadastroCredenciamentoPorUf(uf: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/cadastro/credenciamento/${encodeURIComponent(uf)}`, opcoes);
  }

  /** `GET /v1/cadastro/nfse/cobertura` — Cobertura da NFS-e nacional: quantos municípios o padrão atende */
  getV1CadastroNfseCobertura(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/cadastro/nfse/cobertura`, opcoes);
  }

  /** `GET /v1/cadastro/nfse/municipios` — Municípios de uma UF, priorizados por adesão ao padrão nacional e população */
  getV1CadastroNfseMunicipios(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/cadastro/nfse/municipios`, opcoes);
  }

  /** `GET /v1/capacidades` — Operações que o motor oferece por documento, UF e ambiente, com o estado de cada uma */
  getV1Capacidades(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/capacidades`, opcoes);
  }

  /** `GET /v1/cep/{cep}` — Autopreenche endereço a partir do CEP */
  getV1CepPorCep(cep: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/cep/${encodeURIComponent(cep)}`, opcoes);
  }

  /** `GET /v1/cnpj/{cnpj}` — Consulta e enriquece um CNPJ (cache + fontes públicas) */
  getV1CnpjPorCnpj(cnpj: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/cnpj/${encodeURIComponent(cnpj)}`, opcoes);
  }

  /** `GET /v1/consumidor` — Consumidor da credencial */
  getV1Consumidor(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor`, opcoes);
  }

  /** `GET /v1/consumidor/auditoria` — Trilha de auditoria das ações deste consumidor (mais novas primeiro) */
  getV1ConsumidorAuditoria(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/auditoria`, opcoes);
  }

  /** `GET /v1/consumidor/credenciais` — Credenciais do consumidor */
  getV1ConsumidorCredenciais(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/credenciais`, opcoes);
  }

  /** `POST /v1/consumidor/credenciais` — Emite outra credencial do consumidor (rotação sem janela), com escopos que a atual já tem */
  postV1ConsumidorCredenciais(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/consumidor/credenciais`, opcoes);
  }

  /** `DELETE /v1/consumidor/credenciais/{credencial_id}` — Revoga uma credencial do consumidor */
  deleteV1ConsumidorCredenciaisPorCredencialId(credencial_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/consumidor/credenciais/${encodeURIComponent(credencial_id)}`, opcoes);
  }

  /** `GET /v1/consumidor/tenants` — Tenants que o consumidor alcança (dono ou vinculado) */
  getV1ConsumidorTenants(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/tenants`, opcoes);
  }

  /** `POST /v1/consumidor/tenants` — Cria tenant deste consumidor e devolve a chave do tenant (uma única vez) */
  postV1ConsumidorTenants(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/consumidor/tenants`, opcoes);
  }

  /** `GET /v1/consumidor/tenants/{tenant_id}` — Um tenant alcançável */
  getV1ConsumidorTenantsPorTenantId(tenant_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}`, opcoes);
  }

  /** `GET /v1/consumidor/tenants/{tenant_id}/empresas` — Empresas do tenant */
  getV1ConsumidorTenantsPorTenantIdEmpresas(tenant_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/empresas`, opcoes);
  }

  /** `POST /v1/consumidor/tenants/{tenant_id}/empresas` — Cria empresa (CNPJ raiz) no tenant — só o consumidor dono */
  postV1ConsumidorTenantsPorTenantIdEmpresas(tenant_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/empresas`, opcoes);
  }

  /** `GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}` — Uma empresa */
  getV1ConsumidorTenantsPorTenantIdEmpresasPorEmpresaId(tenant_id: string | number, empresa_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/empresas/${encodeURIComponent(empresa_id)}`, opcoes);
  }

  /** `GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos` — Estabelecimentos da empresa */
  getV1ConsumidorTenantsPorTenantIdEmpresasPorEmpresaIdEstabelecimentos(tenant_id: string | number, empresa_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/empresas/${encodeURIComponent(empresa_id)}/estabelecimentos`, opcoes);
  }

  /** `POST /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos` — Cria estabelecimento (CNPJ completo da raiz da empresa) — só o consumidor dono */
  postV1ConsumidorTenantsPorTenantIdEmpresasPorEmpresaIdEstabelecimentos(tenant_id: string | number, empresa_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/empresas/${encodeURIComponent(empresa_id)}/estabelecimentos`, opcoes);
  }

  /** `GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos/{estabelecimento_id}` — Um estabelecimento */
  getV1ConsumidorTenantsPorTenantIdEmpresasPorEmpresaIdEstabelecimentosPorEstabelecimentoId(tenant_id: string | number, empresa_id: string | number, estabelecimento_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/empresas/${encodeURIComponent(empresa_id)}/estabelecimentos/${encodeURIComponent(estabelecimento_id)}`, opcoes);
  }

  /** `GET /v1/consumidor/uso` — Requisições autenticadas por dia, tenant e operação (leitura/escrita) */
  getV1ConsumidorUso(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/uso`, opcoes);
  }

  /** `GET /v1/consumidor/vinculos` — Vínculos que tenants autorizaram para este consumidor */
  getV1ConsumidorVinculos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/vinculos`, opcoes);
  }

  /** `POST /v1/consumidor/vinculos/{vinculo_id}/credencial` — Emite a credencial deste consumidor para o tenant do vínculo (uma única vez) */
  postV1ConsumidorVinculosPorVinculoIdCredencial(vinculo_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/consumidor/vinculos/${encodeURIComponent(vinculo_id)}/credencial`, opcoes);
  }

  /** `GET /v1/consumidor/webhook` — Mostra o webhook do consumidor (sem expor o segredo) */
  getV1ConsumidorWebhook(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/webhook`, opcoes);
  }

  /** `POST /v1/consumidor/webhook` — Configura o webhook do consumidor e devolve o segredo uma única vez */
  postV1ConsumidorWebhook(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/consumidor/webhook`, opcoes);
  }

  /** `POST /v1/consumidor/webhook/confirmar-rotacao` — Confirma que o receptor já usa o segredo novo: o anterior deixa de valer */
  postV1ConsumidorWebhookConfirmarRotacao(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/consumidor/webhook/confirmar-rotacao`, opcoes);
  }

  /** `GET /v1/consumidor/webhook/entregas` — Entregas de webhook destinadas a este consumidor */
  getV1ConsumidorWebhookEntregas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/webhook/entregas`, opcoes);
  }

  /** `GET /v1/contingencia` — Documentos emitidos em contingência, com prazo de transmissão e situação */
  getV1Contingencia(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/contingencia`, opcoes);
  }

  /** `GET /v1/contingencia/{chave}` — Situação da contingência de um documento */
  getV1ContingenciaPorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/contingencia/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/contingencia/{chave}/epec` — (Re)envia o EPEC da NF-e ao Ambiente Nacional */
  postV1ContingenciaPorChaveEpec(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/contingencia/${encodeURIComponent(chave)}/epec`, opcoes);
  }

  /** `GET /v1/contingencia/{chave}/representacao` — DANFE, DANFE NFC-e, DACTE, DACTE OS ou DAMDFE do documento em contingência */
  getV1ContingenciaPorChaveRepresentacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/contingencia/${encodeURIComponent(chave)}/representacao`, opcoes);
  }

  /** `POST /v1/contingencia/{chave}/transmitir` — Transmite ao autorizador normal o documento emitido em contingência (mesma chave) */
  postV1ContingenciaPorChaveTransmitir(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/contingencia/${encodeURIComponent(chave)}/transmitir`, opcoes);
  }

  /** `GET /v1/credenciais-municipais` — Listar */
  getV1CredenciaisMunicipais(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/credenciais-municipais`, opcoes);
  }

  /** `POST /v1/credenciais-municipais` — Salvar */
  postV1CredenciaisMunicipais(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/credenciais-municipais`, opcoes);
  }

  /** `DELETE /v1/credenciais-municipais/{codigo_ibge}` — Desativar */
  deleteV1CredenciaisMunicipaisPorCodigoIbge(codigo_ibge: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/credenciais-municipais/${encodeURIComponent(codigo_ibge)}`, opcoes);
  }

  /** `GET /v1/emissoes` — Lista as emissões do tenant */
  getV1Emissoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/emissoes`, opcoes);
  }

  /** `POST /v1/emissoes` — Emite a NFS-e de um serviço (idempotente por idempotency_key) */
  postV1Emissoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/emissoes`, opcoes);
  }

  /** `GET /v1/emissoes/cancelamento/motivos` — Motivos de cancelamento aceitos pelo leiaute */
  getV1EmissoesCancelamentoMotivos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/emissoes/cancelamento/motivos`, opcoes);
  }

  /** `GET /v1/emissoes/eventos/disponiveis` — Tipos de evento que o contribuinte pode registrar */
  getV1EmissoesEventosDisponiveis(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/emissoes/eventos/disponiveis`, opcoes);
  }

  /** `GET /v1/emissoes/eventos/tipos` — Catálogo dos 16 tipos de evento da NFS-e (do XSD oficial) */
  getV1EmissoesEventosTipos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/emissoes/eventos/tipos`, opcoes);
  }

  /** `GET /v1/emissoes/{invoice_id}` — Consulta uma emissão, com o XML autorizado */
  getV1EmissoesPorInvoiceId(invoice_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/emissoes/${encodeURIComponent(invoice_id)}`, opcoes);
  }

  /** `POST /v1/emissoes/{invoice_id}/cancelamento` — Cancela a NFS-e autorizada */
  postV1EmissoesPorInvoiceIdCancelamento(invoice_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/emissoes/${encodeURIComponent(invoice_id)}/cancelamento`, opcoes);
  }

  /** `GET /v1/emissoes/{invoice_id}/danfse` — Gera o DANFSe (PDF) localmente a partir do XML autorizado */
  getV1EmissoesPorInvoiceIdDanfse(invoice_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/emissoes/${encodeURIComponent(invoice_id)}/danfse`, opcoes);
  }

  /** `POST /v1/emissoes/{invoice_id}/eventos` — Registra um evento do catálogo na NFS-e */
  postV1EmissoesPorInvoiceIdEventos(invoice_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/emissoes/${encodeURIComponent(invoice_id)}/eventos`, opcoes);
  }

  /** `POST /v1/emissoes/{invoice_id}/reconciliar` — Consulta a DPS persistida e conclui a emissão travada em PROCESSANDO */
  postV1EmissoesPorInvoiceIdReconciliar(invoice_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/emissoes/${encodeURIComponent(invoice_id)}/reconciliar`, opcoes);
  }

  /** `GET /v1/emissoes/{invoice_id}/representacao` — Representação impressa do documento (DANFE simplificado, DANFSe) */
  getV1EmissoesPorInvoiceIdRepresentacao(invoice_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/emissoes/${encodeURIComponent(invoice_id)}/representacao`, opcoes);
  }

  /** `POST /v1/emissoes/{invoice_id}/substituicao` — Substitui a NFS-e por outra (DPS com `subst` no nacional, SubstituirNfse no municipal), idempotente por Idempotency-Key */
  postV1EmissoesPorInvoiceIdSubstituicao(invoice_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/emissoes/${encodeURIComponent(invoice_id)}/substituicao`, opcoes);
  }

  /** `GET /v1/erros` — Lista o catálogo de erros com causa e ação */
  getV1Erros(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/erros`, opcoes);
  }

  /** `GET /v1/erros/{codigo}` — Detalha um código de erro do catálogo */
  getV1ErrosPorCodigo(codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/erros/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `GET /v1/eu` — Quem sou eu, com papéis e permissões */
  getV1Eu(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/eu`, opcoes);
  }

  /** `GET /v1/exportacoes` — Exportações que esta credencial alcança */
  getV1Exportacoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/exportacoes`, opcoes);
  }

  /** `POST /v1/exportacoes` — Pede a exportação de XML em lote (processada pelo worker) */
  postV1Exportacoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/exportacoes`, opcoes);
  }

  /** `GET /v1/exportacoes/{exportacao_id}` — Estado, progresso, contagem e arquivo da exportação */
  getV1ExportacoesPorExportacaoId(exportacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/exportacoes/${encodeURIComponent(exportacao_id)}`, opcoes);
  }

  /** `DELETE /v1/exportacoes/{exportacao_id}` — Cancela a exportação e apaga a cópia gerada (o XML fiscal não é tocado) */
  deleteV1ExportacoesPorExportacaoId(exportacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/exportacoes/${encodeURIComponent(exportacao_id)}`, opcoes);
  }

  /** `GET /v1/exportacoes/{exportacao_id}/arquivo` — Baixa o ZIP da exportação (XML byte a byte e manifesto.json com SHA-256 de cada um) */
  getV1ExportacoesPorExportacaoIdArquivo(exportacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/exportacoes/${encodeURIComponent(exportacao_id)}/arquivo`, opcoes);
  }

  /** `POST /v1/fretes/cotacao` — Calcula o frete do carrinho pelo CEP do cliente */
  postV1FretesCotacao(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/fretes/cotacao`, opcoes);
  }

  /** `DELETE /v1/fretes/credencial` — Revoga a autorização do Melhor Envio neste tenant */
  deleteV1FretesCredencial(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/fretes/credencial`, opcoes);
  }

  /** `GET /v1/fretes/oauth/iniciar` — URL para o lojista autorizar o Melhor Envio */
  getV1FretesOauthIniciar(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/fretes/oauth/iniciar`, opcoes);
  }

  /** `GET /v1/fretes/status` — Situação da autorização */
  getV1FretesStatus(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/fretes/status`, opcoes);
  }

  /** `GET /v1/health` — Readiness: banco e Redis respondem */
  getV1Health(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/health`, opcoes);
  }

  /** `GET /v1/health/circuitos` — Circuitos */
  getV1HealthCircuitos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/health/circuitos`, opcoes);
  }

  /** `GET /v1/health/live` — Liveness: o processo está de pé */
  getV1HealthLive(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/health/live`, opcoes);
  }

  /** `POST /v1/integracoes/brizu/atendimentos` — Brizu: atendimento pago vira NFS-e */
  postV1IntegracoesBrizuAtendimentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integracoes/brizu/atendimentos`, opcoes);
  }

  /** `POST /v1/integracoes/dz23/vendas` — DZ23: venda/fatura paga vira NFS-e */
  postV1IntegracoesDz23Vendas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integracoes/dz23/vendas`, opcoes);
  }

  /** `GET /v1/lotes` — Lista os lotes do tenant */
  getV1Lotes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/lotes`, opcoes);
  }

  /** `POST /v1/lotes` — Importa CSV de emissões e cria o lote */
  postV1Lotes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/lotes`, opcoes);
  }

  /** `GET /v1/lotes/{lote_id}` — Detalhe do lote com relatório linha a linha */
  getV1LotesPorLoteId(lote_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/lotes/${encodeURIComponent(lote_id)}`, opcoes);
  }

  /** `GET /v1/me` — Dados do tenant autenticado */
  getV1Me(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me`, opcoes);
  }

  /** `GET /v1/me/aliquotas-ibscbs/{ano}` — Alíquotas de IBS/CBS informadas pelo tenant para o ano */
  getV1MeAliquotasIbscbsPorAno(ano: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}`, opcoes);
  }

  /** `PUT /v1/me/aliquotas-ibscbs/{ano}` — Grava as alíquotas de IBS/CBS de um ano sem referência oficial (idempotente) */
  putV1MeAliquotasIbscbsPorAno(ano: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}`, opcoes);
  }

  /** `DELETE /v1/me/aliquotas-ibscbs/{ano}` — Apaga as alíquotas de IBS/CBS informadas para o ano */
  deleteV1MeAliquotasIbscbsPorAno(ano: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}`, opcoes);
  }

  /** `GET /v1/me/certificados` — Lista os certificados do tenant */
  getV1MeCertificados(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/certificados`, opcoes);
  }

  /** `POST /v1/me/certificados` — Envia o certificado A1 (.pfx/.p12) e sela no cofre */
  postV1MeCertificados(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/me/certificados`, opcoes);
  }

  /** `GET /v1/me/certificados/saude` — Diagnóstico do certificado ativo */
  getV1MeCertificadosSaude(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/certificados/saude`, opcoes);
  }

  /** `DELETE /v1/me/certificados/{certificado_id}` — Remove o certificado do cofre */
  deleteV1MeCertificadosPorCertificadoId(certificado_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/me/certificados/${encodeURIComponent(certificado_id)}`, opcoes);
  }

  /** `POST /v1/me/certificados/{certificado_id}/ativar` — Ativa um certificado (desativa os demais) */
  postV1MeCertificadosPorCertificadoIdAtivar(certificado_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/me/certificados/${encodeURIComponent(certificado_id)}/ativar`, opcoes);
  }

  /** `GET /v1/me/certificados/{certificado_id}/usos` — Histórico de uso do certificado (auditoria) */
  getV1MeCertificadosPorCertificadoIdUsos(certificado_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/certificados/${encodeURIComponent(certificado_id)}/usos`, opcoes);
  }

  /** `GET /v1/me/config-fiscal` — Lista as configurações fiscais do tenant */
  getV1MeConfigFiscal(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/config-fiscal`, opcoes);
  }

  /** `PUT /v1/me/config-fiscal` — Cria ou atualiza a configuração fiscal de um município */
  putV1MeConfigFiscal(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/config-fiscal`, opcoes);
  }

  /** `GET /v1/me/exportacao` — Exporta os dados do tenant (portabilidade) */
  getV1MeExportacao(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/exportacao`, opcoes);
  }

  /** `GET /v1/me/regras-documento` — Regras de documento do tenant, em ordem */
  getV1MeRegrasDocumento(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/regras-documento`, opcoes);
  }

  /** `PUT /v1/me/regras-documento` — Grava a lista de regras gatilho → condição → ação (substitui a anterior) */
  putV1MeRegrasDocumento(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/regras-documento`, opcoes);
  }

  /** `GET /v1/me/responsavel-tecnico` — Responsável técnico do tenant e os CSRT gravados (só metadados) */
  getV1MeResponsavelTecnico(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/responsavel-tecnico`, opcoes);
  }

  /** `PUT /v1/me/responsavel-tecnico` — Grava os dados do responsável técnico (grupo infRespTec) que vão em toda NF-e, NFC-e, CT-e, CT-e OS e MDF-e do tenant */
  putV1MeResponsavelTecnico(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/responsavel-tecnico`, opcoes);
  }

  /** `PUT /v1/me/responsavel-tecnico/csrt` — Grava (ou troca) um CSRT da UF; o CSRT nunca volta */
  putV1MeResponsavelTecnicoCsrt(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/responsavel-tecnico/csrt`, opcoes);
  }

  /** `DELETE /v1/me/responsavel-tecnico/csrt/{uf}/{id_csrt}` — Apaga um CSRT (revogado na SEFAZ); idempotente */
  deleteV1MeResponsavelTecnicoCsrtPorUfPorIdCsrt(uf: string | number, id_csrt: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/me/responsavel-tecnico/csrt/${encodeURIComponent(uf)}/${encodeURIComponent(id_csrt)}`, opcoes);
  }

  /** `POST /v1/me/rotacionar-chave` — Gera nova API key e invalida a anterior */
  postV1MeRotacionarChave(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/me/rotacionar-chave`, opcoes);
  }

  /** `GET /v1/me/vinculos` — Vínculos deste tenant */
  getV1MeVinculos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/vinculos`, opcoes);
  }

  /** `POST /v1/me/vinculos` — Autoriza outro consumidor a operar este tenant (sem duplicar certificado nem numeração) */
  postV1MeVinculos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/me/vinculos`, opcoes);
  }

  /** `DELETE /v1/me/vinculos/{vinculo_id}` — Revoga o vínculo; a credencial do consumidor vinculado deixa de valer na hora */
  deleteV1MeVinculosPorVinculoId(vinculo_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/me/vinculos/${encodeURIComponent(vinculo_id)}`, opcoes);
  }

  /** `GET /v1/me/webhook` — Mostra a URL configurada (sem expor o segredo) */
  getV1MeWebhook(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/webhook`, opcoes);
  }

  /** `POST /v1/me/webhook` — Configura a URL de webhook e devolve o segredo uma única vez */
  postV1MeWebhook(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/me/webhook`, opcoes);
  }

  /** `POST /v1/me/webhook/confirmar-rotacao` — Confirma que o receptor já usa o segredo novo: o anterior deixa de valer (ONB-060) */
  postV1MeWebhookConfirmarRotacao(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/me/webhook/confirmar-rotacao`, opcoes);
  }

  /** `GET /v1/me/webhook/entregas` — Lista as entregas de webhook do tenant */
  getV1MeWebhookEntregas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/webhook/entregas`, opcoes);
  }

  /** `GET /v1/municipios` — Listar */
  getV1Municipios(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/municipios`, opcoes);
  }

  /** `GET /v1/municipios/{codigo_ibge}` — Obter */
  getV1MunicipiosPorCodigoIbge(codigo_ibge: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/municipios/${encodeURIComponent(codigo_ibge)}`, opcoes);
  }

  /** `POST /v1/nfce/emitir` — Emite NFC-e modelo 65 usando transporte injetável */
  postV1NfceEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/emitir`, opcoes);
  }

  /** `GET /v1/nfce/epec/servicos` — Serviços do EPEC da NFC-e (SEFAZ-SP): endereço da fonte e pendências (não consulta a SEFAZ) */
  getV1NfceEpecServicos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfce/epec/servicos`, opcoes);
  }

  /** `POST /v1/nfce/gerar` — Gera e assina NFC-e (não transmite) */
  postV1NfceGerar(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/gerar`, opcoes);
  }

  /** `GET /v1/nfce/{chave}/cancelamento` — Cancelamento da NFC-e: o pedido e a situação real do evento 110111 (prova gravada) */
  getV1NfcePorChaveCancelamento(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfce/${encodeURIComponent(chave)}/cancelamento`, opcoes);
  }

  /** `POST /v1/nfce/{chave}/cancelamento` — Cancela a NFC-e (evento 110111) — transmite ao autorizador, com a prova gravada */
  postV1NfcePorChaveCancelamento(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/${encodeURIComponent(chave)}/cancelamento`, opcoes);
  }

  /** `POST /v1/nfce/{chave}/cancelamento-substituicao` — Cancela a NFC-e por substituição (evento 110112, NT 2018.004) — transmite ao autorizador */
  postV1NfcePorChaveCancelamentoSubstituicao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/${encodeURIComponent(chave)}/cancelamento-substituicao`, opcoes);
  }

  /** `POST /v1/nfce/{chave}/cancelamento/preparar` — Prepara e assina localmente o evento de cancelamento NFC-e, sem transmissão */
  postV1NfcePorChaveCancelamentoPreparar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/${encodeURIComponent(chave)}/cancelamento/preparar`, opcoes);
  }

  /** `POST /v1/nfce/{chave}/cancelamento/simular` — Registra retorno sintético do cancelamento NFC-e, sem autorização fiscal */
  postV1NfcePorChaveCancelamentoSimular(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/${encodeURIComponent(chave)}/cancelamento/simular`, opcoes);
  }

  /** `GET /v1/nfce/{chave}/recibo` — Consulta o estado local do recibo NFC-e */
  getV1NfcePorChaveRecibo(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfce/${encodeURIComponent(chave)}/recibo`, opcoes);
  }

  /** `POST /v1/nfce/{chave}/recibo` — Enfileira consulta local do recibo NFC-e, sem transmissão */
  postV1NfcePorChaveRecibo(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/${encodeURIComponent(chave)}/recibo`, opcoes);
  }

  /** `POST /v1/nfce/{chave}/recibo/simular` — Registra retorno sintético do recibo NFC-e, sem autorização fiscal */
  postV1NfcePorChaveReciboSimular(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/${encodeURIComponent(chave)}/recibo/simular`, opcoes);
  }

  /** `POST /v1/nfce/{chave}/reconciliar` — Reconcilia NFC-e sem confirmação: consulta a chave e grava o veredito */
  postV1NfcePorChaveReconciliar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/${encodeURIComponent(chave)}/reconciliar`, opcoes);
  }

  /** `GET /v1/nfce/{chave}/regularizacao` — Estado da regularização da NFC-e off-line (a linha que o worker e a rota de transmissão atualizam) */
  getV1NfcePorChaveRegularizacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfce/${encodeURIComponent(chave)}/regularizacao`, opcoes);
  }

  /** `POST /v1/nfce/{chave}/regularizacao` — Regulariza agora a NFC-e off-line, pelo mesmo caminho do worker (transmite com a mesma chave) */
  postV1NfcePorChaveRegularizacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/${encodeURIComponent(chave)}/regularizacao`, opcoes);
  }

  /** `POST /v1/nfce/{chave}/regularizacao/simular` — Registra retorno sintético da regularização, sem autorização fiscal */
  postV1NfcePorChaveRegularizacaoSimular(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfce/${encodeURIComponent(chave)}/regularizacao/simular`, opcoes);
  }

  /** `GET /v1/nfce/{chave}/situacao` — Consulta a situação da NFC-e modelo 65 na SEFAZ (não altera nada) */
  getV1NfcePorChaveSituacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfce/${encodeURIComponent(chave)}/situacao`, opcoes);
  }

  /** `POST /v1/nfe/dfe/consultar` — Consulta a distribuição DF-e no Ambiente Nacional e grava o que voltou */
  postV1NfeDfeConsultar(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/dfe/consultar`, opcoes);
  }

  /** `GET /v1/nfe/dfe/controle` — Último NSU conhecido e lacunas a fechar antes de dizer que a lista está completa */
  getV1NfeDfeControle(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfe/dfe/controle`, opcoes);
  }

  /** `GET /v1/nfe/dfe/recebidos` — Documentos fiscais recebidos por distribuição DF-e, do NSU mais recente */
  getV1NfeDfeRecebidos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfe/dfe/recebidos`, opcoes);
  }

  /** `GET /v1/nfe/documentos` — Lista as NF-e emitidas por este tenant (mais recentes primeiro) */
  getV1NfeDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfe/documentos`, opcoes);
  }

  /** `POST /v1/nfe/emitir` — Emite a NF-e: reserva número, assina, valida e transmite */
  postV1NfeEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/emitir`, opcoes);
  }

  /** `POST /v1/nfe/gerar` — Gera e assina a NF-e (não transmite) */
  postV1NfeGerar(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/gerar`, opcoes);
  }

  /** `POST /v1/nfe/inutilizacao` — Inutiliza faixa de numeração de NF-e ou NFC-e (transmite ao autorizador) */
  postV1NfeInutilizacao(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/inutilizacao`, opcoes);
  }

  /** `POST /v1/nfe/recibos/{recibo}` — Consulta o recibo do lote assíncrono e aplica o desfecho nos documentos */
  postV1NfeRecibosPorRecibo(recibo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/recibos/${encodeURIComponent(recibo)}`, opcoes);
  }

  /** `GET /v1/nfe/status` — Consulta o status do serviço de autorização de NF-e (não emite) */
  getV1NfeStatus(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfe/status`, opcoes);
  }

  /** `POST /v1/nfe/{chave}/cancelar` — Cancela a NF-e (evento 110111) — transmite ao autorizador */
  postV1NfePorChaveCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/${encodeURIComponent(chave)}/cancelar`, opcoes);
  }

  /** `POST /v1/nfe/{chave}/carta-correcao` — Registra carta de correção (evento 110110) — transmite ao autorizador */
  postV1NfePorChaveCartaCorrecao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/${encodeURIComponent(chave)}/carta-correcao`, opcoes);
  }

  /** `GET /v1/nfe/{chave}/danfe` — Gera o DANFE (PDF) de uma NF-e autorizada */
  getV1NfePorChaveDanfe(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfe/${encodeURIComponent(chave)}/danfe`, opcoes);
  }

  /** `GET /v1/nfe/{chave}/eventos-rtc` — Histórico de eventos da reforma registrados do tenant para a chave */
  getV1NfePorChaveEventosRtc(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc`, opcoes);
  }

  /** `POST /v1/nfe/{chave}/eventos-rtc` — Registra um evento da reforma (IBS/CBS) na NF-e já emitida */
  postV1NfePorChaveEventosRtc(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc`, opcoes);
  }

  /** `GET /v1/nfe/{chave}/manifestacoes` — Histórico de manifestações registradas do tenant para a chave */
  getV1NfePorChaveManifestacoes(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfe/${encodeURIComponent(chave)}/manifestacoes`, opcoes);
  }

  /** `POST /v1/nfe/{chave}/manifestar` — Manifesta ao autorizador uma NF-e recebida (ciência, confirmação, desconhecimento, não realizada) */
  postV1NfePorChaveManifestar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/${encodeURIComponent(chave)}/manifestar`, opcoes);
  }

  /** `POST /v1/nfe/{chave}/reconciliar` — Reconcilia documento sem confirmação: consulta a chave e grava o veredito */
  postV1NfePorChaveReconciliar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/${encodeURIComponent(chave)}/reconciliar`, opcoes);
  }

  /** `GET /v1/nfe/{chave}/situacao` — Consulta a situação da NF-e na SEFAZ (não altera nada) */
  getV1NfePorChaveSituacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfe/${encodeURIComponent(chave)}/situacao`, opcoes);
  }

  /** `POST /v1/nfse/lotes-rps` — Envia um lote de RPS ao município (RecepcionarLoteRps, assíncrono) */
  postV1NfseLotesRps(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfse/lotes-rps`, opcoes);
  }

  /** `GET /v1/nfse/lotes-rps/{lote_id}` — Situação do lote de RPS e de cada item, sem consultar o município */
  getV1NfseLotesRpsPorLoteId(lote_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfse/lotes-rps/${encodeURIComponent(lote_id)}`, opcoes);
  }

  /** `POST /v1/nfse/lotes-rps/{lote_id}/consultar` — Consulta o município (ConsultarLoteRps) e conclui as notas do lote já processado */
  postV1NfseLotesRpsPorLoteIdConsultar(lote_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfse/lotes-rps/${encodeURIComponent(lote_id)}/consultar`, opcoes);
  }

  /** `GET /v1/nfse/municipal/faixa` — NFS-e do tenant entre dois números (ConsultarNfsePorFaixa) */
  getV1NfseMunicipalFaixa(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfse/municipal/faixa`, opcoes);
  }

  /** `GET /v1/nfse/municipal/prestadas` — NFS-e prestadas pelo tenant no município (ConsultarNfseServicoPrestado) */
  getV1NfseMunicipalPrestadas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfse/municipal/prestadas`, opcoes);
  }

  /** `GET /v1/nfse/municipal/tomadas` — NFS-e em que o tenant é tomador ou intermediário (ConsultarNfseServicoTomado) */
  getV1NfseMunicipalTomadas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfse/municipal/tomadas`, opcoes);
  }

  /** `GET /v1/rejeicoes` — Lista as rejeições do autorizador com causa, ação e se repetir adianta */
  getV1Rejeicoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/rejeicoes`, opcoes);
  }

  /** `GET /v1/rejeicoes/{modelo}/{codigo}` — Detalha um código de rejeição do modelo */
  getV1RejeicoesPorModeloPorCodigo(modelo: string | number, codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/rejeicoes/${encodeURIComponent(modelo)}/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `GET /v1/representacoes` — Lista as representações impressas disponíveis */
  getV1Representacoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/representacoes`, opcoes);
  }

  /** `POST /v1/representacoes` — Gera DANFE ou etiquetas a partir do XML autorizado */
  postV1Representacoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/representacoes`, opcoes);
  }

  /** `GET /v1/tabelas/cest` — Busca CEST por código, NCM ou descrição (só vigente) */
  getV1TabelasCest(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/cest`, opcoes);
  }

  /** `GET /v1/tabelas/cest/{codigo}` — Consulta um CEST por código (inclui revogado, com a flag) */
  getV1TabelasCestPorCodigo(codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/cest/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `GET /v1/tabelas/nbs` — Busca NBS por código ou descrição */
  getV1TabelasNbs(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/nbs`, opcoes);
  }

  /** `GET /v1/tabelas/nbs/{codigo}` — Consulta uma NBS por código */
  getV1TabelasNbsPorCodigo(codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/nbs/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `GET /v1/tabelas/ncm` — Busca NCM por código ou descrição */
  getV1TabelasNcm(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/ncm`, opcoes);
  }

  /** `GET /v1/tabelas/ncm/{codigo}` — Consulta um NCM por código (com vigência) */
  getV1TabelasNcmPorCodigo(codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/ncm/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `GET /v1/tax/aliquotas` — Alíquotas de referência de IBS/CBS por ano */
  getV1TaxAliquotas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tax/aliquotas`, opcoes);
  }

  /** `GET /v1/tax/aliquotas/{ano}` — Alíquota de referência de um ano específico */
  getV1TaxAliquotasPorAno(ano: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tax/aliquotas/${encodeURIComponent(ano)}`, opcoes);
  }

  /** `GET /v1/tax/audit` — Listar Por Trace */
  getV1TaxAudit(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tax/audit`, opcoes);
  }

  /** `GET /v1/tax/audit/{registro_id}` — Obter Laudo */
  getV1TaxAuditPorRegistroId(registro_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tax/audit/${encodeURIComponent(registro_id)}`, opcoes);
  }

  /** `GET /v1/tax/audit/{registro_id}/integridade` — Verificar Laudo */
  getV1TaxAuditPorRegistroIdIntegridade(registro_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tax/audit/${encodeURIComponent(registro_id)}/integridade`, opcoes);
  }

  /** `GET /v1/tax/classificacoes` — Catálogo de classificação tributária do IBS/CBS (cClassTrib) */
  getV1TaxClassificacoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tax/classificacoes`, opcoes);
  }

  /** `GET /v1/tax/classificacoes/catalogo` — Procedência e tamanho do catálogo de classificações */
  getV1TaxClassificacoesCatalogo(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tax/classificacoes/catalogo`, opcoes);
  }

  /** `GET /v1/tax/classificacoes/{codigo}` — Consulta uma classificação pelo código */
  getV1TaxClassificacoesPorCodigo(codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tax/classificacoes/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `POST /v1/tax/simular` — Simula CBS e IBS de uma NFS-e com parâmetros explícitos */
  postV1TaxSimular(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tax/simular`, opcoes);
  }

  /** `GET /v1/tenants` — Lista tenants (administrativo) */
  getV1Tenants(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tenants`, opcoes);
  }

  /** `POST /v1/tenants` — Cria um tenant e devolve a API key (uma única vez) */
  postV1Tenants(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tenants`, opcoes);
  }

  /** `GET /v1/transportes/consulta` — Consulta por chave de CT-e, CT-e OS ou MDF-e e reconcilia o documento */
  getV1TransportesConsulta(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/transportes/consulta`, opcoes);
  }

  /** `POST /v1/transportes/cte` — Gera e assina um CT-e (não transmite) */
  postV1TransportesCte(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte`, opcoes);
  }

  /** `POST /v1/transportes/cte-os` — Gera e assina um CT-e OS (modelo 67; não transmite) */
  postV1TransportesCteOs(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte-os`, opcoes);
  }

  /** `POST /v1/transportes/cte-os/emitir` — Emite CT-e OS: gera, assina, valida, transmite (CTeRecepcaoOSV4) e persiste o protocolo */
  postV1TransportesCteOsEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte-os/emitir`, opcoes);
  }

  /** `GET /v1/transportes/cte-os/{chave}` — Situação do CT-e OS gravado neste tenant, com os eventos */
  getV1TransportesCteOsPorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/transportes/cte-os/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/transportes/cte-os/{chave}/cancelar` — Cancela um CT-e OS autorizado (evento 110111) */
  postV1TransportesCteOsPorChaveCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte-os/${encodeURIComponent(chave)}/cancelar`, opcoes);
  }

  /** `POST /v1/transportes/cte-os/{chave}/carta-correcao` — Registra carta de correção de um CT-e OS autorizado (evento 110110) */
  postV1TransportesCteOsPorChaveCartaCorrecao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte-os/${encodeURIComponent(chave)}/carta-correcao`, opcoes);
  }

  /** `POST /v1/transportes/cte-os/{chave}/desacordo` — Tomador declara a prestação do CT-e OS recebido em desacordo (evento 610110) */
  postV1TransportesCteOsPorChaveDesacordo(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte-os/${encodeURIComponent(chave)}/desacordo`, opcoes);
  }

  /** `POST /v1/transportes/cte-os/{chave}/desacordo/cancelar` — Tomador cancela o desacordo do CT-e OS recebido (evento 610111) */
  postV1TransportesCteOsPorChaveDesacordoCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte-os/${encodeURIComponent(chave)}/desacordo/cancelar`, opcoes);
  }

  /** `POST /v1/transportes/cte-os/{chave}/gtv` — Informa as GTV de um CT-e OS de transporte de valores autorizado (evento 110170) */
  postV1TransportesCteOsPorChaveGtv(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte-os/${encodeURIComponent(chave)}/gtv`, opcoes);
  }

  /** `GET /v1/transportes/cte-os/{chave}/xml` — XML do CT-e OS gravado neste tenant (cteOSProc quando autorizado) */
  getV1TransportesCteOsPorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/transportes/cte-os/${encodeURIComponent(chave)}/xml`, opcoes);
  }

  /** `POST /v1/transportes/cte-simplificado` — Gera e assina um CT-e Simplificado (modelo 57, tpCTe 5 ou 6; não transmite) */
  postV1TransportesCteSimplificado(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte-simplificado`, opcoes);
  }

  /** `POST /v1/transportes/cte-simplificado/emitir` — Emite CT-e Simplificado: gera, assina, valida, transmite (CTeRecepcaoSimpV4) e persiste o protocolo */
  postV1TransportesCteSimplificadoEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte-simplificado/emitir`, opcoes);
  }

  /** `POST /v1/transportes/cte/emitir` — Emite CT-e: gera, assina, valida, transmite e persiste o protocolo */
  postV1TransportesCteEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/emitir`, opcoes);
  }

  /** `POST /v1/transportes/cte/{chave}/cancelar` — Cancela um CT-e autorizado (evento 110111) */
  postV1TransportesCtePorChaveCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/${encodeURIComponent(chave)}/cancelar`, opcoes);
  }

  /** `POST /v1/transportes/cte/{chave}/carta-correcao` — Registra carta de correção de um CT-e autorizado (evento 110110) */
  postV1TransportesCtePorChaveCartaCorrecao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/${encodeURIComponent(chave)}/carta-correcao`, opcoes);
  }

  /** `POST /v1/transportes/cte/{chave}/comprovante-entrega` — Registra o comprovante de entrega de um CT-e autorizado (evento 110180) */
  postV1TransportesCtePorChaveComprovanteEntrega(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/${encodeURIComponent(chave)}/comprovante-entrega`, opcoes);
  }

  /** `POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar` — Cancela o comprovante de entrega de um CT-e (evento 110181) */
  postV1TransportesCtePorChaveComprovanteEntregaCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/${encodeURIComponent(chave)}/comprovante-entrega/cancelar`, opcoes);
  }

  /** `POST /v1/transportes/cte/{chave}/desacordo` — Tomador declara a prestação do CT-e recebido em desacordo (evento 610110) */
  postV1TransportesCtePorChaveDesacordo(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/${encodeURIComponent(chave)}/desacordo`, opcoes);
  }

  /** `POST /v1/transportes/cte/{chave}/desacordo/cancelar` — Tomador cancela o desacordo do CT-e recebido (evento 610111) */
  postV1TransportesCtePorChaveDesacordoCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/${encodeURIComponent(chave)}/desacordo/cancelar`, opcoes);
  }

  /** `POST /v1/transportes/cte/{chave}/insucesso-entrega` — Registra o insucesso na entrega de um CT-e autorizado (evento 110190) */
  postV1TransportesCtePorChaveInsucessoEntrega(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/${encodeURIComponent(chave)}/insucesso-entrega`, opcoes);
  }

  /** `POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar` — Cancela o insucesso na entrega de um CT-e (evento 110191) */
  postV1TransportesCtePorChaveInsucessoEntregaCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/${encodeURIComponent(chave)}/insucesso-entrega/cancelar`, opcoes);
  }

  /** `POST /v1/transportes/cte/{chave}/registro-multimodal` — Registra informações do multimodal num CT-e multimodal autorizado (evento 110160) */
  postV1TransportesCtePorChaveRegistroMultimodal(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/cte/${encodeURIComponent(chave)}/registro-multimodal`, opcoes);
  }

  /** `POST /v1/transportes/mdfe` — Gera e assina um MDF-e (não transmite) */
  postV1TransportesMdfe(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe`, opcoes);
  }

  /** `POST /v1/transportes/mdfe/distribuicao/consultar` — Consulta a distribuição DF-e do MDF-e (MDFeDistribuicaoDFe) e grava o que voltou */
  postV1TransportesMdfeDistribuicaoConsultar(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe/distribuicao/consultar`, opcoes);
  }

  /** `GET /v1/transportes/mdfe/distribuicao/controle` — Último NSU, lacunas e espera da distribuição DF-e do MDF-e, por interessado e ambiente */
  getV1TransportesMdfeDistribuicaoControle(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/transportes/mdfe/distribuicao/controle`, opcoes);
  }

  /** `GET /v1/transportes/mdfe/distribuicao/recebidos` — MDF-e e eventos recebidos por distribuição DF-e, do NSU mais recente */
  getV1TransportesMdfeDistribuicaoRecebidos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/transportes/mdfe/distribuicao/recebidos`, opcoes);
  }

  /** `POST /v1/transportes/mdfe/emitir` — Emite MDF-e: gera, assina, valida, transmite e persiste o protocolo */
  postV1TransportesMdfeEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe/emitir`, opcoes);
  }

  /** `GET /v1/transportes/mdfe/nao-encerrados` — Consulta os MDF-e não encerrados do emitente no autorizador (MDFeConsNaoEnc) */
  getV1TransportesMdfeNaoEncerrados(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/transportes/mdfe/nao-encerrados`, opcoes);
  }

  /** `POST /v1/transportes/mdfe/{chave}/alteracao-pagamento` — Altera o pagamento do serviço de um MDF-e autorizado (evento 110118) */
  postV1TransportesMdfePorChaveAlteracaoPagamento(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe/${encodeURIComponent(chave)}/alteracao-pagamento`, opcoes);
  }

  /** `POST /v1/transportes/mdfe/{chave}/cancelar` — Cancela um MDF-e autorizado (evento 110111) */
  postV1TransportesMdfePorChaveCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe/${encodeURIComponent(chave)}/cancelar`, opcoes);
  }

  /** `POST /v1/transportes/mdfe/{chave}/condutores` — Inclui condutor em um MDF-e autorizado (evento 110114) */
  postV1TransportesMdfePorChaveCondutores(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe/${encodeURIComponent(chave)}/condutores`, opcoes);
  }

  /** `POST /v1/transportes/mdfe/{chave}/confirmacao-servico` — Contratante confirma o serviço de um MDF-e recebido (evento 110117) */
  postV1TransportesMdfePorChaveConfirmacaoServico(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe/${encodeURIComponent(chave)}/confirmacao-servico`, opcoes);
  }

  /** `POST /v1/transportes/mdfe/{chave}/dfe` — Inclui DF-e em um MDF-e com carregamento posterior (evento 110115) */
  postV1TransportesMdfePorChaveDfe(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe/${encodeURIComponent(chave)}/dfe`, opcoes);
  }

  /** `POST /v1/transportes/mdfe/{chave}/encerrar` — Encerra um MDF-e autorizado (evento 110112) */
  postV1TransportesMdfePorChaveEncerrar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe/${encodeURIComponent(chave)}/encerrar`, opcoes);
  }

  /** `POST /v1/transportes/mdfe/{chave}/pagamento-operacao` — Informa o pagamento da operação de um MDF-e autorizado (evento 110116) */
  postV1TransportesMdfePorChavePagamentoOperacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/transportes/mdfe/${encodeURIComponent(chave)}/pagamento-operacao`, opcoes);
  }

  /** `GET /v1/transportes/status` — Consulta o status do serviço de CT-e ou MDF-e (não emite) */
  getV1TransportesStatus(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/transportes/status`, opcoes);
  }

  /** `POST /v1/tributario/calcular` — Calcula um tributo a partir de base e alíquota informadas */
  postV1TributarioCalcular(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/calcular`, opcoes);
  }

  /** `GET /v1/tributario/codigos/{grupo}` — Lista os códigos fiscais oficiais de um grupo (ex.: ICMS40, PISNT, ICMSSN101) */
  getV1TributarioCodigosPorGrupo(grupo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tributario/codigos/${encodeURIComponent(grupo)}`, opcoes);
  }

  /** `GET /v1/tributario/grupos` — Lista os grupos de código disponíveis para uma tag */
  getV1TributarioGrupos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tributario/grupos`, opcoes);
  }

  /** `POST /v1/tributario/regime/calcular` — Tributos do item por regime (Presumido, Real, Simples e MEI), com memória, fundamento e fontes */
  postV1TributarioRegimeCalcular(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/regime/calcular`, opcoes);
  }

  /** `POST /v1/tributario/simples/previa` — Prévia do Simples Nacional: valor do mês e partilha por tributo, com memória e fontes */
  postV1TributarioSimplesPrevia(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/simples/previa`, opcoes);
  }

  /** `POST /v1/tributario/simular` — Pré-visualiza o documento: valores e tributos por item, com memória, antes de emitir */
  postV1TributarioSimular(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/simular`, opcoes);
  }

  /** `GET /v1/version` — Versão do serviço e do contrato */
  getV1Version(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/version`, opcoes);
  }

  /** `GET /v2/capacidades` — O que cada modelo faz no contrato v2 */
  getV2Capacidades(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/capacidades`, opcoes);
  }

  /** `GET /v2/nfce/credenciais/csc` — CSC configurados da NFC-e: só metadados (existe, idToken, datas) */
  getV2NfceCredenciaisCsc(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfce/credenciais/csc`, opcoes);
  }

  /** `PUT /v2/nfce/credenciais/csc` — Grava (ou troca) o CSC e o idToken da NFC-e de uma UF e ambiente; o CSC nunca volta */
  putV2NfceCredenciaisCsc(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v2/nfce/credenciais/csc`, opcoes);
  }

  /** `GET /v2/preflight` — O que falta para emitir: certificado, CSC, credenciamento, cadastro municipal, série, ambiente */
  getV2Preflight(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/preflight`, opcoes);
  }

  /** `GET /v2/recebidos` — Documentos recebidos, um por chave, em ordem de NSU, com cursor, filtros e lacunas */
  getV2Recebidos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos`, opcoes);
  }

  /** `GET /v2/recebidos/controle` — Último NSU, maior NSU, lacunas e espera da distribuição, por interessado e ambiente */
  getV2RecebidosControle(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos/controle`, opcoes);
  }

  /** `POST /v2/recebidos/sincronizar` — Busca um lote na distribuição DF-e (distNSU contínuo ou consNSU de lacuna) e grava o que veio */
  postV2RecebidosSincronizar(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/recebidos/sincronizar`, opcoes);
  }

  /** `GET /v2/recebidos/{chave}` — Detalhe estruturado do documento recebido, com os eventos distribuídos para a chave */
  getV2RecebidosPorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v2/recebidos/{chave}/manifestacao` — Manifestação do destinatário sobre a NF-e recebida (ciência, confirmação, desconhecimento, não realizada) */
  postV2RecebidosPorChaveManifestacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/recebidos/${encodeURIComponent(chave)}/manifestacao`, opcoes);
  }

  /** `GET /v2/recebidos/{chave}/pdf` — DANFE, DAMDFE, DACTE ou DACTE OS do documento recebido, gerado do XML completo; só resumo é 409 (nunca PDF em branco) */
  getV2RecebidosPorChavePdf(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos/${encodeURIComponent(chave)}/pdf`, opcoes);
  }

  /** `GET /v2/recebidos/{chave}/xml` — XML completo (nfeProc, mdfeProc, cteProc, cteOSProc) recebido, com ETag e X-Sha256; só resumo é 409 */
  getV2RecebidosPorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos/${encodeURIComponent(chave)}/xml`, opcoes);
  }

  /** `POST /v2/vendas` — Registra a venda/pedido; a regra da empresa decide NF-e, NFC-e ou NFS-e e quando emitir */
  postV2Vendas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/vendas`, opcoes);
  }

  /** `GET /v2/vendas/{referencia}` — A venda, a regra que decidiu e o estado do documento */
  getV2VendasPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/vendas/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `POST /v2/vendas/{referencia}/pagamento-confirmado` — Gatilho: pagamento confirmado → emitir pela regra da empresa (idempotente) */
  postV2VendasPorReferenciaPagamentoConfirmado(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/vendas/${encodeURIComponent(referencia)}/pagamento-confirmado`, opcoes);
  }

  /** `GET /v2/version` — Versão da API e do contrato */
  getV2Version(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/version`, opcoes);
  }

  /** `POST /v2/webhooks/entregas/{entrega_id}/reprocessar` — Recoloca na fila uma entrega de webhook que falhou (mesma entrega, sem duplicar aviso) */
  postV2WebhooksEntregasPorEntregaIdReprocessar(entrega_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/webhooks/entregas/${encodeURIComponent(entrega_id)}/reprocessar`, opcoes);
  }

  /** `GET /v2/{modelo}/contingencia` — Modalidades de contingência do modelo e o que o motor faz em cada uma */
  getV2PorModeloContingencia(modelo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/contingencia`, opcoes);
  }

  /** `POST /v2/{modelo}/documentos` — Emite o documento: valida, monta, assina, valida no XSD e transmite */
  postV2PorModeloDocumentos(modelo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/documentos`, opcoes);
  }

  /** `GET /v2/{modelo}/documentos/{referencia}` — Estado do documento com prova, sem ir à autoridade */
  getV2PorModeloDocumentosPorReferencia(modelo: string | number, referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova */
  getV2PorModeloDocumentosPorReferenciaEventos(modelo: string | number, referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/{modelo}/documentos/{referencia}/eventos` — Pede um evento (cancelamento, cancelamento por substituição, carta de correção) com prova */
  postV2PorModeloDocumentosPorReferenciaEventos(modelo: string | number, referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) */
  postV2PorModeloDocumentosPorReferenciaEventosPorIdempotenciaReconsultar(modelo: string | number, referencia: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFe) */
  getV2PorModeloDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(modelo: string | number, referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/pdf` — Representação impressa (DANFE/DANFCe) gerada do XML; sem prova, com a marca de sem valor fiscal */
  getV2PorModeloDocumentosPorReferenciaPdf(modelo: string | number, referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/{modelo}/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia) */
  postV2PorModeloDocumentosPorReferenciaReconsultar(modelo: string | number, referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/xml` — XML autorizado com o protocolo (nfeProc) */
  getV2PorModeloDocumentosPorReferenciaXml(modelo: string | number, referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/{modelo}/inutilizacoes` — Inutiliza uma faixa de numeração, idempotente por referência, com prova */
  postV2PorModeloInutilizacoes(modelo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/inutilizacoes`, opcoes);
  }

  /** `GET /v2/{modelo}/series/{serie}` — Próximo número, último autorizado e lacunas conhecidas da série */
  getV2PorModeloSeriesPorSerie(modelo: string | number, serie: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/series/${encodeURIComponent(serie)}`, opcoes);
  }

  /** `GET /v2/{modelo}/status-servico` — Status do autorizador da UF (consStatServ); nunca emite */
  getV2PorModeloStatusServico(modelo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/status-servico`, opcoes);
  }

  /** `GET /version` — Versão do serviço e do contrato */
  getVersion(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/version`, opcoes);
  }
}

// </rotas-geradas>
