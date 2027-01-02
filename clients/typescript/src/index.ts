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
 * - BP-e modelo 63 (`/v1/bpe`): emitir (normal ou contingência off-line), consultar, status e eventos;
 * - BP-e TM (`/v1/bpe-tm`) e BP-e TA (`/v1/bpe-ta`): as mesmas operações, com o leiaute e o serviço de cada uma;
 * - erro tipado com `codigo` estável (o ERP compara código, nunca mensagem).
 *
 * O contrato completo está em `docs/integrations/dz23.md`.
 */

/** Resultado de `POST /v1/nfe/emitir`. `autorizada` só é `true` com protocolo do autorizador. */
export interface NfeEmitida {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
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
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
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
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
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
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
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
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  chave: string;
  tipo_evento: string;
  descricao: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  ja_estava_registrada: boolean;
  /** Com 573: como registrar outra sequência por decisão declarada. */
  proxima_acao: string | null;
  nova_sequencia_declarada: boolean;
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
/** Resposta de `POST /v1/tributario/simples/apuracao`: o essencial; o OpenAPI traz todos os campos. */
export interface ApuracaoSimples {
  competencia: string;
  /** `calculada` ou `pendente` (totais nulos). */
  situacao: string;
  valor_devido: string | null;
  valor_suspenso: string | null;
  total_por_tributo: { tributo: string; devido: string; suspenso: string }[];
  pendencias: {
    codigo: string;
    motivo: string;
    estabelecimento: string;
  }[];
  avisos: string[];
  versao_regra: string;
  [campo: string]: unknown;
}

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
  /** Alíquota efetiva da faixa (LC 123/2006, art. 18, §1º-A); pode diferir da aplicada. */
  aliquota_efetiva: string;
  aliquota_efetiva_exata: string;
  /** Soma dos percentuais efetivos dos tributos no DAS: a que multiplica a receita. */
  aliquota_aplicada: string;
  /** 28 algarismos, para conferência; o valor que vale é `valor_devido`, calculado com a fração exata. */
  aliquota_aplicada_exata: string;
  valor_devido: string;
  partilha: Array<{
    tributo: string;
    percentual: string;
    valor_exato: string;
    valor: string;
    ajuste_residuo: string;
  }>;
  /** Leitura da norma sem confirmação em fonte oficial que entrou no valor; vazio quando não há. */
  avisos: string[];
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
  /** O que conferir antes de usar o valor, como a CBS de 2027 sem o ato que a fixa. */
  avisos: string[];
}

/** Resposta de `POST /v1/tributario/venda/calcular`: dinheiro em centavos; itens contados a partir de 1. */
export interface TributosDaVenda {
  situacao: "calculado" | "pendente" | "recusado";
  crt: string;
  /** Para juntar ao pedido da `/v2`; `null` enquanto houver pendência ou recusa. */
  v2: {
    emitente: Record<string, string>;
    itens: Array<Record<string, unknown>>;
    total: Record<string, unknown>;
    calculo: { id: string; motor: string; arredondamento: string };
  } | null;
  valor_das_mercadorias_cents: number;
  /** O que os tributos somam ao preço. */
  acrescimos: {
    vST_cents: number;
    vFCPST_cents: number;
    vICMSMonoReten_cents: number;
    vIPI_cents: number;
    vIBS_cents: number;
    vCBS_cents: number;
    soma_cents: number;
  } | null;
  valor_da_nota_cents: number | null;
  /** O que `pag.detPag` tem de fechar; 0 quando a nota não cobra nada, e `razao_do_total` diz por quê. */
  total_a_pagar_cents: number | null;
  razao_do_total: string | null;
  itens: Array<{
    item: number;
    situacao: "calculado" | "pendente" | "recusado";
    v2: Record<string, unknown> | null;
    memoria: CalculoPorRegime["tributos"];
    pendencias: Array<{ campo: string; motivo: string; detalhe: string }>;
    recusas: Array<{ campo: string; regra: string; esperado: unknown; recebido: unknown }>;
  }>;
  pendencias: Array<{ campo: string; motivo: string; detalhe: string }>;
  avisos: Array<{ codigo: string; mensagem: string; fonte: string; item: number | null }>;
}

/** Resposta de `POST /v1/tributario/devolucao/calcular`: dinheiro em centavos; itens contados a partir de 1. */
export interface TributosDaDevolucao {
  situacao: TributosDaVenda["situacao"];
  crt: string;
  /** Partes prontas do pedido da `/v2`; `null` enquanto houver pendência ou recusa. */
  v2: {
    finNFe: "4";
    tpNF: "0" | "1";
    NFref: Array<{ refNFe: string }>;
    emitente: Record<string, string>;
    itens: Array<Record<string, unknown>>;
    total: Record<string, unknown>;
    pag: Record<string, unknown>;
    /** Texto com os valores que não foram aos campos próprios. */
    infCpl: string | null;
    calculo: { id: string; motor: string; arredondamento: string };
  } | null;
  /** O que esta devolução vale; o pagamento da nota é 0. */
  valor_da_nota_cents: number | null;
  acrescimos: TributosDaVenda["acrescimos"];
  fora_dos_campos: Record<string, number>;
  itens: Array<Omit<TributosDaVenda["itens"][number], "memoria">>;
  avisos: TributosDaVenda["avisos"];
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
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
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
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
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
  | "AUTORIZACAO_DE_OUTRO_XML"
  | "AUTORIZADOR_TIMEOUT"
  | "CALCULO_TRIBUTARIO_INVALIDO"
  | "ISS_NAO_APURADO"
  | "CANCELAMENTO_NFCE_CONFLITO"
  | "CAPACIDADE_INDISPONIVEL"
  | "CERTIFICADO_AUSENTE"
  | "CSC_AUSENTE"
  | "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
  | "CERTIFICADO_CPF_DIVERGENTE"
  | "CNPJ_ALFANUMERICO_NAO_ACEITO"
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
  | "EMITENTE_CPF_NAO_CADASTRADO"
  | "EMITENTE_CPF_NAO_SUPORTADO"
  | "SERIE_DO_PRODUTOR_EM_USO"
  | "EVENTO_FORA_DO_PRAZO"
  | "EVENTO_INEXISTENTE_NO_MODELO"
  | "EVENTO_NAO_ENCONTRADO"
  | "EVENTO_NAO_PERMITIDO_NO_ESTADO"
  | "EVENTO_SEQUENCIA_EM_USO"
  | "IDEMPOTENCIA_CABECALHO_DIVERGENTE"
  | "IDEMPOTENCIA_CONFLITO"
  | "IDEMPOTENCIA_EM_ANDAMENTO"
  | "LEIAUTE_INDISPONIVEL_NA_DATA"
  | "LIMITADOR_INDISPONIVEL"
  | "TRILHA_INDISPONIVEL"
  | "MODELO_SEM_MOTOR"
  | "MUNICIPIO_NAO_ADERENTE"
  | "MUNICIPIO_SEM_DRIVER"
  | "CREDENCIAL_MUNICIPAL_AUSENTE"
  | "CORPO_GRANDE_DEMAIS"
  | "DISTRIBUICAO_JA_CONFIGURADA"
  | "NFCE_NAO_SUPORTADA"
  | "NFE_REFORMA_SEM_FONTE"
  | "NUMERO_EM_USO"
  | "PEDIDO_INVALIDO"
  | "REGRA_LEIAUTE"
  | "REPRESENTACAO_BLOQUEADA"
  | "GERADOR_DE_PDF_OCUPADO"
  | "SIMPLES_DIVERGENCIA_DE_FONTES"
  | "SIMPLES_NAO_SUPORTADO"
  | "SIMPLES_SEM_TABELA_VIGENTE"
  | "SIMULACAO_FISCAL_DESABILITADA"
  | "DOCUMENTO_DE_SIMULACAO"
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
  | "EXPORTACAO_FORA_DA_DELEGACAO"
  | "IMPORTACAO_NAO_ENCONTRADA"
  | "IMPORTACAO_ARQUIVO_INVALIDO"
  | "IMPORTACAO_LIMITE"
  | "IMPORTACAO_FILA_CHEIA"
  | "IMPORTACAO_ENVIO_LENTO"
  | "IMPORTACAO_ENVIO_ILEGIVEL"
  | "IMPORTACAO_EXPIRADA"
  | "IMPORTACAO_JA_CONFIRMADA"
  | "IMPORTACAO_HASH_DIVERGENTE"
  | "IMPORTACAO_SEM_LINHA_VALIDA"
  | "IMPORTACAO_LINHA_NAO_EMITIDA"
  | "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
  | "INTEGRA_CONTADOR_CREDENCIAL_INVALIDA"
  | "INTEGRA_CONTADOR_CREDENCIAL_ILEGIVEL"
  | "INTEGRA_CONTADOR_ENTRADA_INVALIDA"
  | "INTEGRA_CONTADOR_ACESSO_NEGADO"
  | "INTEGRA_CONTADOR_PROCURACAO_AUSENTE"
  | "INTEGRA_CONTADOR_RECUSA_SERPRO"
  | "INTEGRA_CONTADOR_INACESSIVEL"
  | "INTEGRA_CONTADOR_RESULTADO_INDETERMINADO"
  | "INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA"
  | "INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE"
  | "INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA"
  | "INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO"
  | "INTEGRA_CONTADOR_OPERACAO_EM_ABERTO"
  | "INTEGRA_CONTADOR_OPERACAO_NAO_ENCONTRADA"
  | "INTEGRA_CONTADOR_TIPO_DECLARACAO_DIVERGENTE"
  | "INTEGRA_CONTADOR_CONTRATANTE_DIVERGENTE"
  | "INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA"
  | "INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO"
  | "INTEGRA_CONTADOR_LIMITE_EXCEDIDO"
  | "RNTRC_AUSENTE"
  | "TAF_AUSENTE"
  | "EVENTO_REVOGADO"
  | "INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO"
  | "INTEGRA_CONTADOR_TERMO_INVALIDO"
  | "CHAVES_LIMITE"
  | "CONSUMIDOR_NAO_ADOTAVEL"
  | "CREDENCIAL_JA_EM_USO"
  | "PRODUCAO_SERIA_PERDIDA"
  | "SUSPENSO_PELA_PLATAFORMA"
  | "REVOGACAO_SIMULTANEA"
  | "LOGO_FORMATO_NAO_ACEITO"
  | "LOGO_GRANDE_DEMAIS"
  | "LOGO_PIXELS_DEMAIS"
  | "LOGO_ILEGIVEL"
  | "LOGO_OCUPADO"
  | "CALCULO_OCUPADO";

/** Integra Contador (ADR 0042): ambiente do simulador em processo ou do gateway do Serpro. */
export type AmbienteIntegra = "simulacao" | "producao";

/** `CredencialOut` — só se está configurada e de qual contratante; o segredo nunca volta. */
export interface CredencialIntegra {
  configurada: boolean;
  contratante_cnpj: string | null;
  atualizada_em: string | null;
}

/** `ConsultaOut` — `dados` é o objeto oficial do serviço, decodificado. */
export interface ConsultaIntegra {
  ambiente: AmbienteIntegra;
  id_servico: string;
  mensagens: { codigo: string; texto: string }[];
  dados: unknown;
  resposta_sha256: string;
}

/** `OperacaoOut` — declaração ou guia, com a situação e a prova (corpo da Receita como chegou). */
export interface OperacaoIntegra {
  operacao_id: string;
  situacao: "enviando" | "concluida" | "recusada" | "nao_enviada" | "indeterminada";
  ambiente: AmbienteIntegra;
  id_servico: string;
  contribuinte: string;
  periodo_apuracao: string | null;
  numero_declaracao: string | null;
  numero_das: string | null;
  http_status: number | null;
  codigo_erro: string | null;
  mensagens: { codigo: string; texto: string }[];
  dados: unknown;
  confirmado_em: string | null;
  concluido_em: string | null;
  prova: { sha256: string; corpo: string } | null;
  aviso: string | null;
}

/**
 * `DeclaracaoIn` do PGDAS-D. `declaracao` segue o objeto oficial (camelCase, sem `tipoDeclaracao`);
 * `conferencia` tem `previa` (rbt12 e anexo por atividade) **ou** `valores` (por código de tributo).
 * Para transmitir, `confirmacao` repete o CNPJ e o período.
 */
export interface DeclaracaoPgdasd {
  ambiente: AmbienteIntegra;
  contribuinte: string;
  periodo_apuracao: string;
  tipo: "original" | "retificadora";
  declaracao: Record<string, unknown>;
  conferencia:
    | { previa: { rbt12: string; anexos: Record<string, "I" | "II" | "III" | "IV" | "V"> } }
    | { valores: { codigoTributo: number; valor: string }[] };
  confirmacao?: { contribuinte: string; periodo_apuracao: string };
}

/** `DasIn` — DAS mensal, de cobrança, de processo ou avulso. */
export interface DasPgdasd {
  ambiente: AmbienteIntegra;
  contribuinte: string;
  tipo: "mensal" | "cobranca" | "processo" | "avulso";
  periodo_apuracao?: string;
  data_consolidacao?: string;
  numero_processo?: number;
  tributos?: { codigo: number; valor: string; codMunicipio?: number; uf?: string }[];
  prorrogacao_especial?: number;
}

/** `LimitesIn`/`LimitesOut` — teto de requisições e orçamento por janela em produção (D37, só o dono). */
export interface LimitesIntegra {
  janela: "dia" | "mes";
  teto_requisicoes: number;
  orcamento_centavos: number;
  aviso_percentual?: number;
}

/** `ConsumoOut` — uso da janela atual; `preco_centavos` é o preço estimado por tipo de caminho. */
export interface ConsumoIntegra {
  configurado: boolean;
  inicio_janela: string | null;
  requisicoes: number;
  custo_centavos: number;
  teto_requisicoes: number | null;
  orcamento_centavos: number | null;
  aviso: string | null;
  preco_centavos: Record<string, number>;
}

/**
 * Pedido de serviço pelas rotas genéricas: `servico` é o idServico do catálogo e os demais campos são os do
 * `dados` da página oficial (por exemplo `{ servico: "CONSULTAROPCAOREGIME103", anoCalendario: 2027 }`).
 */
export type PedidoServicoIntegra = { servico: string } & Record<string, unknown>;

/** `ConsultaIn` — `autor` é o procurador (exige termo enviado antes). */
export interface ConsultaServicoIntegra {
  ambiente: AmbienteIntegra;
  contribuinte: string;
  autor?: string;
  pedido: PedidoServicoIntegra;
}

/** `TransmissaoIn` — declaração ou opção; `confirmacao.referencia` repete o ano ou o período do pedido. */
export interface TransmissaoIntegra extends ConsultaServicoIntegra {
  confirmacao?: { contribuinte: string; referencia: string };
}

/** Modelos com motor no contrato v2; o que cada um faz está em `GET /v2/capacidades`. */
export type ModeloV2 =
  | "nfe"
  | "nfce"
  | "nfse-nacional"
  | "nfse-municipal"
  | "cte"
  | "cteos"
  | "cte-simplificado"
  | "mdfe"
  | "nfcom"
  | "nfag"
  | "nfgas"
  | "nf3e"
  | "dce"
  | "bpe"
  | "bpe-tm"
  | "bpe-ta";

/** Aviso da resposta de um documento: código estável, texto e o ato oficial que o sustenta. */
export interface AvisoDeDocumento {
  codigo: string;
  mensagem: string;
  fonte: string;
}

/** Documento do contrato v2: o mesmo envelope para todo modelo (`/v2/{modelo}/documentos`). */
export interface DocumentoV2 {
  modelo: string;
  referencia: string;
  estado:
    | "recebido"
    | "processando"
    | "autorizado"
    | "rejeitado"
    | "denegado"
    | "em_contingencia"
    | "cancelamento_pendente"
    | "cancelado"
    | "encerrado"
    | "situacao_incerta"
    | "erro_envio";
  ja_existia: boolean;
  ambiente: string;
  autoridade: "sefaz" | "sefin_nacional" | "simulador";
  numero: number | null;
  serie: number | null;
  chave: string | null;
  /** Campo ausente é `null`. A NFS-e não tem `nProt`: traz `nNFSe` e `dhProc`. */
  prova: Record<string, string | null>;
  /** `cStat` e `xMotivo` literais da autoridade. */
  rejeicao: Record<string, unknown> | null;
  /** `null` só na NFS-e, sem XML gravado ou com versão que o serviço não reconhece. */
  leiaute: Record<string, string> | null;
  calculo: Record<string, unknown>;
  substitui_referencia: string | null;
  /** Outra tentativa da mesma venda que também tem nota autorizada: o emitente cancela uma no prazo. `null` quando não há,
   * e sempre na NFS-e municipal. */
  outra_nota_da_venda: string | null;
  sequencia_aviso: number;
  /** Não impedem a emissão. Na emissão e na consulta: `TOTAL_COM_CBS_IBS_DE_TESTE` (01 e 02/2027), `ALERTA_SEFAZ_<cMsg>` (NF-e e
   * NFC-e: alerta da SEFAZ; com `cStat` 120 a nota está autorizada), `SIMPLES_SEM_GTRIBSN`,
   * `SIMPLES_REGRA_ADIADA` e `CBS_ZERO_SEM_REGRA`. Na NFS-e nacional, `TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`: saiu com os
   * tributos aproximados (Lei 12.741/2012) em 0,00 porque o pedido não trouxe `documento.valores.trib.totTrib`. Só na emissão da NF-e: `COMPRA_GOV_FORA_DO_ART_473` (alíquota da compra
   * governamental contrária ao art. 473 da LC 214/2025). */
  avisos: AvisoDeDocumento[];
}

/** Evento do contrato v2 (cancelamento, carta de correção, encerramento...). */
export interface EventoV2 {
  tipo: string;
  idempotencia: string;
  estado: "registrado" | "rejeitado" | "situacao_incerta" | "nao_registrado";
  ja_existia: boolean;
  sequencia: number | null;
  prova_evento: Record<string, string | null>;
  rejeicao: Record<string, unknown> | null;
  /** NF-e e NFC-e. Na prorrogação da suspensão do ICMS e no cancelamento dela, o que o Fisco respondeu a este evento (a última
   * vale), lido da distribuição de DF-e; `[]` é resposta que ainda não chegou. Nos outros eventos, `null`. */
  respostas_fisco?: Record<string, unknown>[] | null;
}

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
    /** Na NFS-e, `TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`; não impede a emissão. */
    avisos: AvisoDeDocumento[];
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
  /** `documento` mascara o CPF; `CNPJ` vem nulo quando o emitente é pessoa física. */
  emitente: { documento: string | null; CNPJ: string | null; nome: string | null };
  emissao: string | null;
  /** `vNF` na NF-e; `vCarga` (valor da carga) no MDF-e; `vTPrest` (valor da prestação) no CT-e e no CT-e OS. */
  valor_cents: number | null;
  protocolo: string | null;
  autorizado_em: string | null;
  /** Só NF-e: o MDF-e e o CT-e não têm manifestação do destinatário. */
  manifestacao: ManifestacaoRecebido | null;
  /** A última manifestação pedida não tem prova: a de `manifestacao` pode já não ser a que vale. */
  manifestacao_incerta: boolean;
  manifestacao_em: string | null;
  /**
   * Só NF-e: último dia (`AAAA-MM-DD`) da confirmação, do desconhecimento e da operação não realizada. Informativo: não
   * vale nas situações do Anexo II do Ajuste SINIEF 07/05, e quem decide é o autorizador.
   */
  prazo_manifestacao: string | null;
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
  /** Só no consumo indevido (656): o `ultNSU` que o Ambiente Nacional devolveu. */
  ultimo_nsu_do_an: string | null;
  intervalos_pulados: IntervaloPulado[];
}

/** NSUs que a retomada pelo `ultNSU` de um 656 deixou sem buscar: peça cada um com `nsu`. */
export interface IntervaloPulado {
  de: string;
  ate: string;
  orientacao: string;
  /** No `/v1`, o `tpAmb` do intervalo. */
  ambiente?: string | null;
  motivo?: "documento_ilegivel" | "nsu_inicial_negado" | null;
}

/** Controle de NSU de um interessado e ambiente. */
export interface ControleRecebidos {
  interessado: string;
  ambiente: AmbienteRecebido;
  ultimo_nsu: string;
  max_nsu: string;
  lacunas: string[];
  proxima_consulta_em: string | null;
  motivo_espera: "sem_documentos" | "consumo_indevido" | null;
  ultimo_cstat: string | null;
  completo: boolean;
  ultima_consulta_em: string | null;
  /** Desde quando o pedido é recusado sem chegar ao Ambiente Nacional, por consulta que não é deste tenant. */
  barrado_desde: string | null;
  barrado_motivo: string | null;
  /** O Ambiente Nacional negou o NSU inicial declarado: declare outro enquanto nada chegou da fila. */
  nsu_inicial_negado: {
    nsu_declarado: string;
    cstat: string;
    motivo: string | null;
    max_nsu_do_an: string | null;
    desde: string;
  } | null;
  intervalos_pulados: IntervaloPulado[];
  /** O que barraria uma consulta agora, seja de quem for a consulta que o causou. */
  esperas: Array<{
    motivo: "consumo_indevido" | "sem_documentos" | "limite_consultas" | "consulta_em_andamento";
    ate: string;
  }>;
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

/** `BPeOut` — BP-e gravado (`/v1/bpe`): `autorizado` só com protocolo de 15 dígitos e `bpeProc`, e sem
 * cancelamento nem substituição; `cstat` é sempre o do autorizador (vazio sem resposta). */
export interface BPeOut {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  chave: string;
  numero: number;
  serie: number;
  ambiente: string;
  /** 1 normal, 2 contingência off-line (transmitida depois por `/v1/contingencia/{chave}/transmitir`). */
  tp_emis: string;
  cstat: string;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado: boolean;
  /** A consulta deu a situação 102 (substituição homologada, MOC BP-e §4.2): o bilhete não vale mais. */
  substituido: boolean;
  proxima_acao?: string | null;
  /** Repetição da mesma `Idempotency-Key` com o mesmo corpo: é o bilhete já gravado, nada foi reenviado. */
  ja_existia?: boolean;
  /** Não impedem a emissão; os códigos são `SIMPLES_SEM_GTRIBSN`, `SIMPLES_REGRA_ADIADA` e `CBS_ZERO_SEM_REGRA`. */
  avisos?: AvisoDeDocumento[];
}

/** `EventoBPeOut` — evento do BP-e; `comprovado` só com `procEventoBPe` gravado (o aceite por 631 não tem). */
export interface EventoBPeOut {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  chave: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string | null;
  motivo: string | null;
  protocolo: string | null;
  aceito: boolean;
  duplicado: boolean;
  comprovado: boolean;
  /** Os mesmos avisos do documento, quando algum se aplica ao evento. */
  avisos?: AvisoDeDocumento[];
}

/** Tipos de evento do BP-e que o motor transmite (MOC BP-e 1.00b §7; NTs 2020.001 §1, 2026.001 §3 e §4 e
 * 2026.004 v1.02 §6). */
export type TipoEventoBPe =
  | "cancelamento"
  | "nao_embarque"
  | "alteracao_poltrona"
  | "excesso_bagagem"
  | "vinculacao_pagamento"
  | "cancelamento_vinculacao"
  | "fornecimento_nao_realizado";

/** Variantes do modelo 63 com rota própria: BP-e TM (transporte metropolitano) e BP-e TA (transporte aéreo). */
export type VarianteBPe = "bpe-tm" | "bpe-ta";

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

/** Erro de cliente com status e código preservados. `retryable=false` significa: não insista. */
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
  /** Optante do Simples Nacional: declare, o motor não presume o regime. */
  simples_nacional: boolean;
  /** CRT do prestador: 1 Simples, 2 Simples com excesso de sublimite, 3 regime normal, 4 MEI; declare. */
  regime_tributario: 1 | 2 | 3 | 4;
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
  /** Data do serviço (AAAA-MM-DD), a competência da nota: obrigatória quando `competencia` não é o mês corrente. */
  data_competencia?: string;
  cliente?: { nome?: string; documento?: string; email?: string };
  pedido_id?: string;
}

export interface Emissao {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  valor: number;
  descricao: string;
  competencia?: string;
  /** Data do serviço (AAAA-MM-DD), a competência da nota: obrigatória quando `competencia` não é o mês corrente. */
  data_competencia?: string;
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
  /** Data do serviço (AAAA-MM-DD), a competência da nota: obrigatória quando `competencia` não é o mês corrente. */
  data_competencia?: string;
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
  /** Data do serviço (AAAA-MM-DD), a competência da nota: obrigatória quando `competencia` não é o mês corrente. */
  data_competencia?: string;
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

export type ModeloImportacao = "nfse-nacional" | "nfse-municipal";
export type SituacaoLinhaImportacao = "recusada" | "valida" | "na_fila" | "enviada" | "nao_emitida";

/** Campos do formulário de `enviarImportacao`, com os nomes da rota. */
export interface EmitenteImportacao {
  ambiente: "simulacao" | "homologacao" | "producao";
  emitente_cnpj: string;
  emitente_municipio: string;
  emitente_simples: string;
  emitente_regime_especial: string;
  emitente_simples_apuracao?: string;
  emitente_inscricao_municipal?: string;
}

export interface ErroLinhaImportacao {
  codigo: string;
  campo: string | null;
  motivo: string;
}

export interface LinhaImportacao {
  linha: number;
  referencia: string | null;
  situacao: SituacaoLinhaImportacao;
  valor_cents: number | null;
  /** A referência já tinha documento com o mesmo conteúdo: confirmar não emite outro. */
  ja_existia: boolean;
  erros: ErroLinhaImportacao[];
  documento: { estado: string; chave: string | null; motivo: ErroLinhaImportacao | null } | null;
}

/** Importação em lote da NFS-e: `previa` espera a confirmação com o `hash_previa` dela. */
export interface Importacao {
  id: string;
  modelo: ModeloImportacao;
  ambiente: string;
  estado: "previa" | "confirmada" | "concluida" | "expirada";
  nome_arquivo: string;
  arquivo_sha256: string;
  codificacao: string;
  separador: string;
  colunas: string[];
  colunas_ignoradas: string[];
  linhas_em_branco: number;
  hash_previa: string;
  total_linhas: number;
  validas: number;
  recusadas: number;
  valor_total_cents: number;
  situacoes: Record<string, number>;
  documentos: Record<string, number>;
  nao_conferido: string[];
  expira_em: string | null;
  criada_em: string;
  confirmada_em: string | null;
  concluida_em: string | null;
}

export interface PreviaImportacao extends Importacao {
  linhas: LinhaImportacao[];
}

export interface LinhasImportacao {
  total: number;
  limite: number;
  deslocamento: number;
  itens: LinhaImportacao[];
}

/** Lote de RPS da NFS-e municipal ABRASF 2.04: `enviado` espera `consultarLoteRps` até sair da fila. */
export interface LoteRpsSituacao {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  id: string;
  status: "enviando" | "enviado" | "processado" | "rejeitado" | "ambiguo";
  municipio_ibge: string;
  ambiente: "homologacao" | "producao";
  numero_lote: number;
  protocolo: string | null;
  situacao_municipio: "1" | "2" | "3" | "4" | null;
  mensagem: string | null;
  itens: {
    simulada?: boolean;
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

/** Texto do Convênio s/nº de 1970 (CONFAZ), com o ato que o deu. */
export interface RedacaoCfop {
  titulo: string;
  nota_explicativa: string;
  ato: string;
  inicio: string;
  fim: string | null;
}

export interface ItemCfop {
  codigo: string;
  descricao: string;
  /** Código de grupo (ex.: 5100): não vai em documento, e a fonte não traz a vigência dele. */
  grupo: boolean;
  sentido: "entrada" | "saida";
  destino: "interna" | "interestadual" | "exterior";
  inicio: string | null;
  fim: string | null;
  vigente: boolean | null;
  revogado: boolean;
  indicadores: Record<string, number> | null;
  redacao: RedacaoCfop | null;
}

export interface ListaCfop {
  total: number;
  tamanho_tabela: number;
  itens: ItemCfop[];
  procedencia: Procedencia & {
    fonte_nota_explicativa: string;
    sha256_nota_explicativa: string;
  };
}

/** PIS ou COFINS do item: 01 e 02 levam `aliquota` e `valor`; 04 a 09, só o `cst`. */
export interface PisCofinsDoItem {
  cst: string;
  aliquota?: number | string;
  valor?: number | string;
}

/** Nada é presumido: o que o emissor não declara é 422 com o campo. */
export interface ItemPedidoNfe {
  codigo: string;
  descricao: string;
  ncm: string;
  cfop: string;
  unidade: string;
  quantidade: number | string;
  valor_unitario: number | string;
  desconto?: number | string;
  /** Origem da mercadoria (tabela A do MOC), `0` a `8`. */
  origem: string;
  cst: string;
  aliquota_icms: number | string;
  valor_icms: number | string;
  pis: PisCofinsDoItem;
  cofins: PisCofinsDoItem;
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
  /** Exatamente um entre `cnpj` (letras aceitas) e `cpf` (produtor rural, série 920 a 969). */
  emitente: Endereco & { nome: string; ie: string; crt: string; telefone?: string } & (
      | { cnpj: string; cpf?: never }
      | { cpf: string; cnpj?: never }
    );
  /** `indicador_ie`: 1 contribuinte, 2 isento, 9 não contribuinte. */
  destinatario: Endereco & { documento: string; nome: string; indicador_ie: "1" | "2" | "9" };
  itens: ItemPedidoNfe[];
  /** Série da nota (padrão 1). Emitente `cpf`: 920 a 969, cadastrada em `/v1/me/produtores-rurais`. */
  serie?: number;
  natureza_operacao: string;
  tipo_operacao: "0" | "1";
  finalidade: string;
  consumidor_final: "0" | "1";
  presenca: string;
  forma_pagamento: string;
  modalidade_frete: string;
  modelo?: "55";
  ambiente?: "1" | "2";
  informacoes_adicionais?: string;
  incluir_ibscbs?: boolean;
  validar_ncm?: boolean;
  /** 1 normal; 4 EPEC; 6 SVC-AN; 7 SVC-RS (a SVC tem de ser a da UF do emitente). */
  tipo_emissao?: "1" | "4" | "6" | "7";
  /** Obrigatório fora da emissão normal: `dhCont` e `xJust` (15 a 256). */
  contingencia?: { dh_cont: string; justificativa: string };
}

export interface NfeGerada {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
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
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  chave: string;
  cstat: string;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  /** Presente quando o documento foi emitido em contingência (MDF-e tpEmis 2). */
  contingencia?: Contingencia | null;
  em_processamento?: boolean;
  /** Não impedem a emissão; os códigos são `SIMPLES_SEM_GTRIBSN`, `SIMPLES_REGRA_ADIADA` e `CBS_ZERO_SEM_REGRA`. */
  avisos?: AvisoDeDocumento[];
}

/** `EventoOut`/`EventoMDFeOut` — desfecho de evento de CT-e ou de MDF-e. */
export interface EventoTransporte {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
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

/** Evento de marcação do Fisco (240140, 240160 a 240162, 240170; 240150/240151 só na NFCom). */
export interface EventoFisco {
  tipo_evento: string;
  descricao: string;
  sequencia: number;
  cstat?: string | null;
  protocolo?: string | null;
}

/** `StatusNFComOut` — status do serviço da NFCom: 107 em operação, 108/109 paralisado. */
export interface StatusNFComOut {
  uf: string;
  ambiente: string;
  cstat: string;
  motivo?: string | null;
  em_operacao: boolean;
  recebido_em?: string | null;
  tempo_medio_s?: string | null;
  retorno_previsto?: string | null;
  observacao?: string | null;
}

/** `NFComOut` — NFCom gravada (`/v1/nfcom`): `autorizado` só com protocolo de 16 dígitos e `nfcomProc`; `cstat` é
 * sempre o do autorizador. */
export interface NFComOut {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  chave: string;
  numero: number;
  serie: number;
  ambiente: string;
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado: boolean;
  /** A consulta deu o documento por cancelado (cStat 101) sem o procEvento que prova: nem autorizado nem cancelado. */
  situacao_incerta?: boolean;
  /** O Fisco registrou 240140 (documento de substituição autorizado). */
  substituida?: boolean;
  /** Eventos de marcação do Fisco (§3.6.2 dos MOC) gravados com prova pela consulta. */
  eventos_fisco?: EventoFisco[];
  /** Envio sem desfecho comprovado (sem resposta, ou autorização sem protocolo válido): `cstat` vem nulo. */
  sem_confirmacao?: boolean;
  /** Emitida off-line (`tipo_emissao` 2, MOC NFCom §11): prazo e situação da transmissão posterior. */
  /** Com `sem_confirmacao` (sem resposta ou duplicidade, 204 e 539): a rota que consulta a chave e decide. */
  proxima_acao?: string | null;
  contingencia?: Contingencia | null;
  /** `true` na repetição da mesma `Idempotency-Key`: o documento que ela já tinha criado. */
  ja_existia?: boolean;
  /** Não impedem a emissão; os códigos são `SIMPLES_SEM_GTRIBSN`, `SIMPLES_REGRA_ADIADA` e `CBS_ZERO_SEM_REGRA`. */
  avisos?: AvisoDeDocumento[];
}

/** `NFAgOut` — NFAg gravada (`/v1/nfag`): mesmo contrato da NFCom (`autorizado` só com protocolo de 16 dígitos). */
export type NFAgOut = NFComOut;

/** `StatusNFAgOut` — status do serviço da NFAg (MOC NFAg §4.4): 107 em operação, 108/109 paralisado. */
export interface StatusNFAg {
  cstat: string;
  motivo?: string | null;
  em_operacao: boolean;
  ambiente?: string | null;
  tempo_medio?: string | null;
  retorno_previsto?: string | null;
  momento?: string | null;
}

/** `NFGasOut` — NFGás gravada (`/v1/nfgas`): mesmo contrato da NFCom (`autorizado` só com protocolo de 16 dígitos). */
export type NFGasOut = NFComOut;

/** `StatusNFGas` — status do serviço da NFGás (MOC NFGas §4.4): o mesmo da NFAg. */
export type StatusNFGas = StatusNFAg;

/** `pgto` da vinculação de pagamento (NT 2026.001 v1.01 §3; `TPagamentoRTC`). */
export interface PagamentoVinculado {
  nPag: number;
  idTransacao: string;
  tpMeioPgto: string;
  CNPJReceb: string;
  CNPJBasePSP: string;
}

/** `EventoDCeOut` — cancelamento da DC-e (110111, o único evento dela). */
export interface EventoDCe {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  chave: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string | null;
  motivo: string | null;
  protocolo: string | null;
  /** `true` só com o `procEventoDCe` gravado: a duplicidade (573) sem prova não é aceite. */
  aceito: boolean;
  duplicado: boolean;
  comprovado: boolean;
  proxima_acao?: string | null;
}

/** `StatusDCeOut` — serviço do Ambiente Nacional da DCe (`GET /v1/dce/status`). */
export interface StatusDCe {
  autorizador: string;
  ambiente: string;
  cstat: string;
  motivo: string | null;
  em_operacao: boolean;
  tempo_medio_s: number | null;
  observacao: string | null;
}

/** `DCeOut` — DC-e gravada (`/v1/dce`): `autorizado` só com protocolo de 16 dígitos e `dceProc`; `cstat` é sempre
 * o do autorizador. A DC-e é a declaração de conteúdo de quem NÃO é contribuinte do ICMS (não é documento de venda). */
export interface DCeOut {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  chave: string;
  numero: number;
  serie: number;
  ambiente: string;
  /** 1 normal, 2 contingência off-line (transmissão posterior por `/v1/contingencia/{chave}/transmitir`). */
  tp_emis: string;
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado: boolean;
  /**
   * Sem desfecho comprovado (inclusive SOAP Fault): consulte (`proxima_acao`) antes de reenviar. `cstat` vem nulo sem resposta válida e com o
   * código do autorizador na duplicidade (451, 452 e 453) e no 101 sem o evento de cancelamento.
   */
  sem_confirmacao?: boolean;
  proxima_acao?: string | null;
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
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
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
  /** Não impedem a emissão; os códigos são `SIMPLES_SEM_GTRIBSN`, `SIMPLES_REGRA_ADIADA` e `CBS_ZERO_SEM_REGRA`. */
  avisos?: AvisoDeDocumento[];
}

export interface EventoNf3e {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  tipo_evento: string;
  sequencia: number;
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  /** 135/134/136 com protocolo e `procEventoNF3e` validado no XSD. */
  registrado: boolean;
}

/** `NF3eOut` — NF3e (modelo 66) gravada neste tenant (`/v1/nf3e`). */
export interface Nf3e {
  /** `true` no documento emitido em simulação; ausente no real. */
  simulada?: boolean;
  chave: string;
  numero?: string | null;
  serie?: string | null;
  ambiente: string;
  /** `contingencia`: emitida off-line (`tipo_emissao` 2), pendente de `POST /v1/contingencia/{chave}/transmitir`. */
  situacao: "sem_confirmacao" | "autorizado" | "nao_autorizado" | "cancelado" | "contingencia";
  /** `cStat` da autoridade; nunca um rótulo interno. */
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado_em?: string | null;
  eventos: EventoNf3e[];
  /** Como resolver: presente em `sem_confirmacao` e no número que é de outra nota (539). */
  proxima_acao?: string | null;
  contingencia?: Contingencia | null;
  /** Não impedem a emissão; os códigos são `SIMPLES_SEM_GTRIBSN`, `SIMPLES_REGRA_ADIADA` e `CBS_ZERO_SEM_REGRA`. */
  avisos?: AvisoDeDocumento[];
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

  /** `PUT /v1/me/integra-contador/credencial` — grava a credencial do contrato; o segredo nunca volta. */
  gravarCredencialIntegra(dados: {
    contratante_cnpj: string;
    consumer_key: string;
    consumer_secret: string;
  }): Promise<CredencialIntegra> {
    return this.pedir<CredencialIntegra>("/v1/me/integra-contador/credencial", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(dados),
    });
  }

  /** `GET /v1/me/integra-contador/credencial` */
  credencialIntegra(): Promise<CredencialIntegra> {
    return this.pedir<CredencialIntegra>("/v1/me/integra-contador/credencial");
  }

  /** `DELETE /v1/me/integra-contador/credencial` */
  apagarCredencialIntegra(): Promise<void> {
    return this.pedir<void>("/v1/me/integra-contador/credencial", { method: "DELETE" });
  }

  /** `GET /v1/integra-contador/pgdasd/declaracoes` — índice por ano-calendário **ou** período. */
  declaracoesPgdasd(
    ambiente: AmbienteIntegra,
    contribuinte: string,
    filtro: { ano_calendario: string } | { periodo_apuracao: string },
  ): Promise<ConsultaIntegra> {
    const query = new URLSearchParams({ ambiente, contribuinte, ...filtro });
    return this.pedir<ConsultaIntegra>(`/v1/integra-contador/pgdasd/declaracoes?${query}`);
  }

  /** `GET /v1/integra-contador/pgdasd/declaracoes/ultima` */
  ultimaDeclaracaoPgdasd(
    ambiente: AmbienteIntegra,
    contribuinte: string,
    periodo_apuracao: string,
  ): Promise<ConsultaIntegra> {
    const query = new URLSearchParams({ ambiente, contribuinte, periodo_apuracao });
    return this.pedir<ConsultaIntegra>(`/v1/integra-contador/pgdasd/declaracoes/ultima?${query}`);
  }

  /** `GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}` */
  declaracaoPgdasd(
    ambiente: AmbienteIntegra,
    contribuinte: string,
    numero_declaracao: string,
  ): Promise<ConsultaIntegra> {
    const query = new URLSearchParams({ ambiente, contribuinte });
    return this.pedir<ConsultaIntegra>(
      `/v1/integra-contador/pgdasd/declaracoes/${encodeURIComponent(numero_declaracao)}?${query}`,
    );
  }

  /** `GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato` */
  extratoDasPgdasd(
    ambiente: AmbienteIntegra,
    contribuinte: string,
    numero_das: string,
  ): Promise<ConsultaIntegra> {
    const query = new URLSearchParams({ ambiente, contribuinte });
    return this.pedir<ConsultaIntegra>(
      `/v1/integra-contador/pgdasd/das/${encodeURIComponent(numero_das)}/extrato?${query}`,
    );
  }

  /** `POST /v1/integra-contador/pgdasd/declaracoes/calculo` — valores da Receita sem transmitir. */
  calcularDeclaracaoPgdasd(pedido: DeclaracaoPgdasd): Promise<unknown> {
    return this.pedir<unknown>("/v1/integra-contador/pgdasd/declaracoes/calculo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/integra-contador/pgdasd/declaracoes` — ato oficial perante a Receita. Repetir a mesma
   * `idempotencyKey` nunca transmite de novo; 504 `INTEGRA_CONTADOR_RESULTADO_INDETERMINADO` pede
   * `reconciliarOperacaoIntegra`, nunca outro envio.
   */
  declararPgdasd(pedido: DeclaracaoPgdasd, idempotencyKey: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>("/v1/integra-contador/pgdasd/declaracoes", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/integra-contador/pgdasd/das` — gera o DAS com idempotência. */
  gerarDasPgdasd(pedido: DasPgdasd, idempotencyKey: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>("/v1/integra-contador/pgdasd/das", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/integra-contador/operacoes/{operacao_id}` */
  operacaoIntegra(operacao_id: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>(
      `/v1/integra-contador/operacoes/${encodeURIComponent(operacao_id)}`,
    );
  }

  /**
   * `POST /v1/integra-contador/operacoes/{operacao_id}/reconciliar` — consulta, nunca reenvia. Sem número
   * novo no índice a operação continua aberta (`aviso`): ausência não prova que a Receita não recebeu.
   * `liberarReenvio` é a decisão explícita de quem opera e só vale para operação `indeterminada`.
   */
  reconciliarOperacaoIntegra(operacao_id: string, liberarReenvio = false): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>(
      `/v1/integra-contador/operacoes/${encodeURIComponent(operacao_id)}/reconciliar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ liberar_reenvio: liberarReenvio }),
      },
    );
  }

  /** `PUT /v1/me/integra-contador/limites` — teto e orçamento por janela; sem eles, produção não chama nada. */
  gravarLimitesIntegra(limites: LimitesIntegra): Promise<LimitesIntegra & { configurado: boolean }> {
    return this.pedir<LimitesIntegra & { configurado: boolean }>("/v1/me/integra-contador/limites", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(limites),
    });
  }

  /** `GET /v1/me/integra-contador/limites` */
  limitesIntegra(): Promise<Partial<LimitesIntegra> & { configurado: boolean }> {
    return this.pedir<Partial<LimitesIntegra> & { configurado: boolean }>(
      "/v1/me/integra-contador/limites",
    );
  }

  /** `GET /v1/integra-contador/consumo` — consulte antes de gastar. */
  consumoIntegra(): Promise<ConsumoIntegra> {
    return this.pedir<ConsumoIntegra>("/v1/integra-contador/consumo");
  }

  /**
   * `POST /v1/integra-contador/procuradores/termo` — envia o termo de autorização assinado pelo procurador
   * (XML em base64, sem alteração); o token fica selado no tenant até a meia-noite do dia seguinte.
   */
  enviarTermoProcuradorIntegra(termo: {
    ambiente: AmbienteIntegra;
    procurador: string;
    contribuinte: string;
    xml_base64: string;
  }): Promise<{ procurador: string; expira_em: string }> {
    return this.pedir<{ procurador: string; expira_em: string }>(
      "/v1/integra-contador/procuradores/termo",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(termo),
      },
    );
  }

  /** `POST /v1/integra-contador/consultas` — procurações, regime de apuração, DEFIS e demais leituras. */
  consultarIntegra(pedido: ConsultaServicoIntegra): Promise<ConsultaIntegra> {
    return this.pedir<ConsultaIntegra>("/v1/integra-contador/consultas", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/integra-contador/transmissoes` — ato oficial (DEFIS, opção de regime). Repetir a mesma
   * `idempotencyKey` nunca transmite de novo; 504 pede `reconciliarOperacaoIntegra`.
   */
  transmitirIntegra(pedido: TransmissaoIntegra, idempotencyKey: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>("/v1/integra-contador/transmissoes", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/integra-contador/emissoes` — DAS do MEI, CCMEI e DAS de excesso. A mesma `idempotencyKey`
   * nunca gera outro documento; 504 pede `reconciliarOperacaoIntegra`.
   */
  emitirIntegra(pedido: ConsultaServicoIntegra, idempotencyKey: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>("/v1/integra-contador/emissoes", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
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

  /** `POST /v2/{modelo}/importacoes` — a prévia do CSV ou TXT, linha a linha. Nada é emitido. */
  enviarImportacao(
    modelo: ModeloImportacao,
    arquivo: Blob,
    nomeArquivo: string,
    emitente: EmitenteImportacao,
  ): Promise<PreviaImportacao> {
    const corpo = new FormData();
    corpo.append("arquivo", arquivo, nomeArquivo);
    for (const [nome, valor] of Object.entries(emitente)) {
      if (valor !== undefined) {
        corpo.append(nome, valor);
      }
    }
    return this.pedir<PreviaImportacao>(`/v2/${modelo}/importacoes`, { method: "POST", body: corpo });
  }

  /** `POST /v2/{modelo}/importacoes/{id}/confirmar` — vale uma vez só; cite o `hash_previa` mostrado. */
  confirmarImportacao(modelo: ModeloImportacao, importacaoId: string, hashPrevia: string): Promise<Importacao> {
    return this.pedir<Importacao>(
      `/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}/confirmar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ hash_previa: hashPrevia }),
      },
    );
  }

  /** `POST /v2/{modelo}/importacoes/{id}/cancelar` — desiste das linhas ainda não enviadas, ou descarta a prévia. */
  cancelarImportacao(modelo: ModeloImportacao, importacaoId: string): Promise<Importacao> {
    return this.pedir<Importacao>(
      `/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}/cancelar`,
      { method: "POST" },
    );
  }

  /** `GET /v2/{modelo}/importacoes/{id}` — linhas por situação e documentos por estado. */
  importacao(modelo: ModeloImportacao, importacaoId: string): Promise<Importacao> {
    return this.pedir<Importacao>(`/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}`);
  }

  /** `GET /v2/{modelo}/importacoes/{id}/linhas` — situação, motivo e documento de cada linha. */
  linhasDaImportacao(
    modelo: ModeloImportacao,
    importacaoId: string,
    filtro: { situacao?: SituacaoLinhaImportacao; limite?: number; deslocamento?: number } = {},
  ): Promise<LinhasImportacao> {
    const consulta = new URLSearchParams();
    for (const [nome, valor] of Object.entries(filtro)) {
      if (valor !== undefined) {
        consulta.append(nome, String(valor));
      }
    }
    return this.pedir<LinhasImportacao>(
      `/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}/linhas?${consulta.toString()}`,
    );
  }

  /** `GET /v2/{modelo}/importacoes/{id}/recusadas` — CSV das linhas sem nota, para corrigir e reenviar. */
  async baixarRecusadas(modelo: ModeloImportacao, importacaoId: string): Promise<ArrayBuffer> {
    const resposta = await this.obterBruto(
      `/v2/${modelo}/importacoes/${encodeURIComponent(importacaoId)}/recusadas`,
    );
    return resposta.arrayBuffer();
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

  /** `GET /v1/tabelas/cfop?q=` — só CFOP vigente; código com ou sem ponto. */
  buscarCfop(termo: string, limite = 20): Promise<ListaCfop> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaCfop>(`/v1/tabelas/cfop?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/cfop/{codigo}` — consulta com vigência opcional; inclui revogado, com a flag. */
  consultarCfop(codigo: string, quando?: string): Promise<ItemCfop> {
    const consulta = quando ? `?quando=${encodeURIComponent(quando)}` : "";
    return this.pedir<ItemCfop>(`/v1/tabelas/cfop/${encodeURIComponent(codigo)}${consulta}`);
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
   * Exige chave com escopo explícito e `Idempotency-Key`. Repetir a **mesma** chave com o **mesmo pedido** devolve o
   * mesmo documento (`ja_existia: true`), então o retry do lado do cliente é seguro apenas com a chave repetida.
   * A mesma chave com outro pedido, ou usada por outro tipo de documento, é 409 `IDEMPOTENCIA_CONFLITO` (nada é
   * emitido): uma venda nova precisa de chave nova.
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
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo envio nem novo
   * número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  emitirCte(
    pedido: Record<string, unknown>,
    idempotencyKey?: string,
  ): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/cte/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}) },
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
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo envio nem novo
   * número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  emitirMdfe(
    pedido: Record<string, unknown>,
    idempotencyKey?: string,
  ): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/mdfe/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}) },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/cte-simplificado/emitir` — transmite o CT-e Simplificado (modelo 57, tpCTe 5 ou 6).
   *
   * O corpo é o `CTeSimplificadoTransmissaoIn` do OpenAPI. Depois de emitido é um CT-e: consulta, eventos e DACTE
   * são os do CT-e.
   *
   * `idempotencyKey` é obrigatória (rota nova): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo
   * envio nem novo número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  emitirCteSimplificado(
    pedido: Record<string, unknown>,
    idempotencyKey: string,
  ): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/cte-simplificado/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...{ "Idempotency-Key": idempotencyKey } },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/cte-simplificado` — XML do CT-e Simplificado (`CTeSimp`) assinado, sem transmitir.
   *
   * O corpo é o `CTeSimplificadoIn` do OpenAPI.
   *
   * `idempotencyKey` é obrigatória (rota nova): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo
   * envio nem novo número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  async gerarCteSimplificado(pedido: Record<string, unknown>, idempotencyKey: string): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/cte-simplificado`, {
      method: "POST",
      headers: {
        ...this.cabecalhos(),
        "Content-Type": "application/json",
        "Idempotency-Key": idempotencyKey,
      },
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
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo envio nem novo
   * número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  emitirCteOs(
    pedido: Record<string, unknown>,
    idempotencyKey?: string,
  ): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/cte-os/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}) },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/cte-os` — XML do CT-e OS (modelo 67) assinado, sem transmitir.
   *
   * O corpo é o `CTeOSIn` do OpenAPI.
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo envio nem novo
   * número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  async gerarCteOs(pedido: Record<string, unknown>, idempotencyKey?: string): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/cte-os`, {
      method: "POST",
      headers: {
        ...this.cabecalhos(),
        "Content-Type": "application/json",
        ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
      },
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

  /**
   * `POST /v1/nf3e/emitir` — emite a NF3e (modelo 66): numera, confere, assina, valida no XSD e transmite.
   *
   * O corpo é o `NF3eEmissaoIn` do OpenAPI (tributos prontos em `_cents`/`_ppm`). Exige `Idempotency-Key`: repetir a
   * **mesma** chave devolve a NF3e já gravada, sem novo envio.
   */
  emitirNf3e(pedido: Record<string, unknown>, idempotencyKey: string): Promise<Nf3e> {
    return this.pedir<Nf3e>("/v1/nf3e/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nf3e/{chave}` — situação da NF3e gravada neste tenant, com os eventos. */
  obterNf3e(chave: string): Promise<Nf3e> {
    return this.pedir<Nf3e>(`/v1/nf3e/${encodeURIComponent(chave)}`);
  }

  /** `GET /v1/nf3e/{chave}/xml` — `nf3eProc` quando autorizada; a NF3e assinada quando não. */
  async xmlNf3e(chave: string): Promise<string> {
    const resposta = await this.obterBruto(`/v1/nf3e/${encodeURIComponent(chave)}/xml`);
    return resposta.text();
  }

  /** `GET /v1/nf3e/{chave}/pdf` — DANF3E gerado do XML guardado. */
  async pdfNf3e(chave: string): Promise<ArrayBuffer> {
    const resposta = await this.obterBruto(`/v1/nf3e/${encodeURIComponent(chave)}/pdf`);
    return resposta.arrayBuffer();
  }

  /** `POST /v1/nf3e/{chave}/consultar` — pergunta ao autorizador e grava o veredito com prova; nunca reenvia. */
  consultarNf3e(chave: string): Promise<Nf3e> {
    return this.pedir<Nf3e>(`/v1/nf3e/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/nf3e/{chave}/cancelar` — evento 110111 (cancelamento da NF3e). */
  cancelarNf3e(chave: string, justificativa: string): Promise<Nf3e> {
    return this.pedir<Nf3e>(`/v1/nf3e/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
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
   * `POST /v1/nfcom/emitir` — NFCom (modelo 62): confere, numera, gera, assina e transmite.
   *
   * O corpo é o `NFComEmitirIn` do OpenAPI (tags do leiaute com sufixo `_cents`/`_ppm`/`_dec`). `Idempotency-Key`
   * obrigatória: repetir a **mesma** chave com o mesmo corpo devolve o mesmo documento (`ja_existia`). Com `tipo_emissao: "2"` e
   * `contingencia: {dh_cont, justificativa}` a NFCom sai off-line (MOC §11), sem transmitir: depois,
   * `transmitirContingencia(chave)` até o fim do primeiro dia útil seguinte.
   */
  emitirNfcom(pedido: Record<string, unknown>, idempotencyKey: string): Promise<NFComOut> {
    return this.pedir<NFComOut>("/v1/nfcom/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/nfcom/{chave}/consultar` — consulta a NFCom no autorizador e completa a prova. */
  consultarNfcom(chave: string): Promise<NFComOut> {
    return this.pedir<NFComOut>(`/v1/nfcom/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/nfcom/{chave}/cancelar` — evento 110111 (único evento do emitente da NFCom). */
  cancelarNfcom(chave: string, justificativa: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfcom/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `GET /v1/nfcom/status-servico` — status do serviço de autorização da NFCom na UF (MOC §4.4); não emite. */
  statusNfcom(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<StatusNFComOut> {
    const consulta = `uf=${encodeURIComponent(uf)}&ambiente=${encodeURIComponent(ambiente)}`;
    return this.pedir<StatusNFComOut>(`/v1/nfcom/status-servico?${consulta}`, { method: "GET" });
  }

  /** `POST /v1/nfcom/{chave}/vincular-pagamento` — evento 110300 (NT NFCom 2026.001 v1.01 §3). */
  vincularPagamentoNfcom(chave: string, pgto: PagamentoVinculado): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfcom/${encodeURIComponent(chave)}/vincular-pagamento`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pgto }),
    });
  }

  /** `POST /v1/nfcom/{chave}/cancelar-vinculacao` — evento 110301 (NT NFCom 2026.001 v1.01 §4). */
  cancelarVinculacaoNfcom(chave: string, protocoloVinculacao: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfcom/${encodeURIComponent(chave)}/cancelar-vinculacao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ protocolo_vinculacao: protocoloVinculacao }),
    });
  }

  /**
   * `POST /v1/nfag/emitir` — NFAg (modelo 75): confere, numera, gera, assina e transmite (ou, com
   * `tipo_emissao: "2"` e `contingencia`, emite off-line sem transmitir, MOC NFAg §11). `Idempotency-Key` obrigatória, como em `emitirNfcom`.
   */
  emitirNfag(pedido: Record<string, unknown>, idempotencyKey: string): Promise<NFAgOut> {
    return this.pedir<NFAgOut>("/v1/nfag/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/nfag/{chave}/consultar` — consulta a NFAg no autorizador e completa a prova. */
  consultarNfag(chave: string): Promise<NFAgOut> {
    return this.pedir<NFAgOut>(`/v1/nfag/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `GET /v1/nfag/status-servico` — status do serviço de autorização da NFAg na UF. */
  statusNfag(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<StatusNFAg> {
    const consulta = new URLSearchParams({ uf, ambiente });
    return this.pedir<StatusNFAg>(`/v1/nfag/status-servico?${consulta.toString()}`);
  }

  /** `POST /v1/nfag/{chave}/cancelar` — evento 110111. */
  cancelarNfag(chave: string, justificativa: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfag/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `POST /v1/nfag/{chave}/vincular-pagamento` — evento 110300 (NT 2026.001 v1.01 §3). */
  vincularPagamentoNfag(chave: string, pgto: PagamentoVinculado): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfag/${encodeURIComponent(chave)}/vincular-pagamento`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pgto }),
    });
  }

  /** `POST /v1/nfag/{chave}/cancelar-vinculacao` — evento 110301 (NT 2026.001 v1.01 §4). */
  cancelarVinculacaoNfag(chave: string, protocoloVinculacao: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfag/${encodeURIComponent(chave)}/cancelar-vinculacao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ protocolo_vinculacao: protocoloVinculacao }),
    });
  }

  /**
   * `POST /v1/nfgas/emitir` — NFGás (modelo 76): confere, numera, gera, assina e transmite (ou, com
   * `tipo_emissao: "2"` e `contingencia`, emite off-line sem transmitir, MOC NFGas §11). `Idempotency-Key` obrigatória, como em `emitirNfcom`.
   */
  emitirNfgas(pedido: Record<string, unknown>, idempotencyKey: string): Promise<NFGasOut> {
    return this.pedir<NFGasOut>("/v1/nfgas/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/nfgas/{chave}/consultar` — consulta a NFGás no autorizador e completa a prova. */
  consultarNfgas(chave: string): Promise<NFGasOut> {
    return this.pedir<NFGasOut>(`/v1/nfgas/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `GET /v1/nfgas/status-servico` — status do serviço de autorização da NFGás na UF. */
  statusNfgas(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<StatusNFGas> {
    const consulta = new URLSearchParams({ uf, ambiente });
    return this.pedir<StatusNFGas>(`/v1/nfgas/status-servico?${consulta.toString()}`);
  }

  /** `POST /v1/nfgas/{chave}/cancelar` — evento 110111. */
  cancelarNfgas(chave: string, justificativa: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfgas/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `POST /v1/nfgas/{chave}/vincular-pagamento` — evento 110300 (NT 2026.001 v1.01 §3). */
  vincularPagamentoNfgas(chave: string, pgto: PagamentoVinculado): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfgas/${encodeURIComponent(chave)}/vincular-pagamento`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pgto }),
    });
  }

  /** `POST /v1/nfgas/{chave}/cancelar-vinculacao` — evento 110301 (NT 2026.001 v1.01 §4). */
  cancelarVinculacaoNfgas(chave: string, protocoloVinculacao: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfgas/${encodeURIComponent(chave)}/cancelar-vinculacao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ protocolo_vinculacao: protocoloVinculacao }),
    });
  }

  /**
   * `POST /v1/dce/emitir` — DC-e (modelo 99): confere, numera, gera, assina e transmite (ou, com
   * `contingencia_offline`, gera sem transmitir).
   *
   * O corpo é o `DCeEmitirIn` do OpenAPI (`emissor` + `documento` com as tags do leiaute e sufixo `_cents`/`_dec`;
   * `documento.emit.condicao` declara o enquadramento do remetente, regra C02-30). Exige `Idempotency-Key`: repetir
   * a **mesma** chave devolve a DC-e já gravada, sem novo envio.
   */
  emitirDce(pedido: Record<string, unknown>, idempotencyKey: string): Promise<DCeOut> {
    return this.pedir<DCeOut>("/v1/dce/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/dce` — gera e assina a DC-e em homologação (`DCeIn`), sem transmitir; devolve o XML. */
  async gerarDce(pedido: Record<string, unknown>): Promise<string> {
    const resposta = await this.obterBruto("/v1/dce", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
    return resposta.text();
  }

  /** `GET /v1/dce/status` — serviço do Ambiente Nacional da DCe para a UF. */
  statusDce(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<StatusDCe> {
    const parametros = new URLSearchParams({ uf, ambiente });
    return this.pedir<StatusDCe>(`/v1/dce/status?${parametros.toString()}`);
  }

  /** `GET /v1/dce/{chave}` — situação da DC-e gravada, sem ir ao autorizador. */
  obterDce(chave: string): Promise<DCeOut> {
    return this.pedir<DCeOut>(`/v1/dce/${encodeURIComponent(chave)}`);
  }

  /** `GET /v1/dce/{chave}/xml` — `dceProc` guardado (409 sem autorização). */
  async xmlDce(chave: string): Promise<string> {
    const resposta = await this.obterBruto(`/v1/dce/${encodeURIComponent(chave)}/xml`);
    return resposta.text();
  }

  /** `GET /v1/dce/{chave}/dace` — DACE em PDF, gerada do XML guardado. */
  async daceDce(chave: string, modelo: "completa" | "resumida" = "completa"): Promise<ArrayBuffer> {
    const resposta = await this.obterBruto(
      `/v1/dce/${encodeURIComponent(chave)}/dace?modelo=${modelo}`,
    );
    return resposta.arrayBuffer();
  }

  /** `POST /v1/dce/{chave}/consultar` — consulta a DC-e no autorizador e completa a prova. */
  consultarDce(chave: string): Promise<DCeOut> {
    return this.pedir<DCeOut>(`/v1/dce/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/dce/{chave}/cancelar` — evento 110111 (único da DC-e); `aceito` só com o `procEventoDCe` gravado. */
  cancelarDce(chave: string, justificativa: string): Promise<EventoDCe> {
    return this.pedir<EventoDCe>(`/v1/dce/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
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
   * é obrigatória só no último, e opcional no `210220`. `registrar_nova_sequencia` é decisão declarada, só com o tipo em 573.
   */
  manifestar(
    chave: string,
    pedido: {
      tipo: "210200" | "210210" | "210220" | "210240";
      justificativa?: string;
      ambiente?: "1" | "2";
      registrar_nova_sequencia?: boolean;
    },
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
  manifestacoes(
    chave: string,
    opcoes: { ambiente?: "1" | "2" } = {},
  ): Promise<{
    chave: string;
    manifestacoes: Array<{
      chave: string;
      tipo_evento: string;
      sequencia: number;
      cstat: string;
      motivo: string | null;
      protocolo: string | null;
      registrada_em: string;
      ambiente: "1" | "2";
    }>;
  }> {
    const sufixo = opcoes.ambiente ? `?ambiente=${opcoes.ambiente}` : "";
    return this.pedir(`/v1/nfe/${chave}/manifestacoes${sufixo}`);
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
   * `POST /v1/tributario/simples/apuracao` — o mês do Simples com a receita segregada por estabelecimento,
   * atividade e qualificação de cada tributo.
   *
   * Valores em texto decimal. Sem a folha que o Fator R pede, `situacao` é `pendente` e os totais são `null`.
   */
  apurarSimples(pedido: Record<string, unknown>): Promise<ApuracaoSimples> {
    return this.pedir<ApuracaoSimples>("/v1/tributario/simples/apuracao", {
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

  /**
   * `POST /v1/tributario/venda/calcular` — tributos da venda inteira, prontos para o pedido da `/v2`.
   *
   * Vai a venda com a classificação que a loja já tem (NCM, CFOP, CSOSN ou CST). O que volta em `v2` é juntado ao
   * pedido sem retoque. Dado que falta deixa a `situacao` em `pendente`, com o campo exato e `v2` nulo.
   */
  tributosDaVenda(pedido: Record<string, unknown>): Promise<TributosDaVenda> {
    return this.pedir<TributosDaVenda>("/v1/tributario/venda/calcular", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/tributario/devolucao/calcular` — a parte devolvida de uma nota, pelos valores dela.
   *
   * Cada item leva o original como foi no pedido da `/v2`, o que volta agora e o que já voltou. O controle do que já voltou é
   * de quem chama: a soma das devoluções fecha a nota original no centavo.
   */
  tributosDaDevolucao(pedido: Record<string, unknown>): Promise<TributosDaDevolucao> {
    return this.pedir<TributosDaDevolucao>("/v1/tributario/devolucao/calcular", {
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
   * `POST /v1/transportes/cte` — XML do CT-e assinado (`application/xml`), sem transmitir.
   *
   * O corpo é o `CTeIn` do OpenAPI.
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número; com
   * outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  async gerarCte(pedido: Record<string, unknown>, idempotencyKey?: string): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/cte`, {
      method: "POST",
      headers: {
        ...this.cabecalhos(),
        "Content-Type": "application/json",
        ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
      },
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

  /** `POST /v1/transportes/mdfe` — XML do MDF-e assinado (`application/xml`), sem transmitir. `idempotencyKey` é opcional. */
  async gerarMdfe(pedido: Record<string, unknown>, idempotencyKey?: string): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/mdfe`, {
      method: "POST",
      headers: {
        ...this.cabecalhos(),
        "Content-Type": "application/json",
        ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
      },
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
    largura?: "80" | "58",
  ): Promise<ArrayBuffer> {
    const bobina = largura ? `&largura=${largura}` : "";
    const resposta = await this.http(
      `${this.baseUrl}/v1/contingencia/${encodeURIComponent(chave)}/representacao?via=${via}${bobina}`,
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
   * `POST /v2/recebidos/configurar` — informa o último NSU que o interessado já recebeu em outro sistema; a
   * distribuição contínua parte dele. Pode ser corrigido até o primeiro documento chegar; depois, 409
   * `DISTRIBUICAO_JA_CONFIGURADA`.
   */
  configurarRecebidos(pedido: {
    nsu_inicial: string;
    modelo?: ModeloRecebido;
    ambiente?: AmbienteRecebido;
    interessado?: string;
  }): Promise<ControleRecebidos> {
    return this.pedir<ControleRecebidos>("/v2/recebidos/configurar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v2/{modelo}/documentos` — emite pelo contrato v2. A `referencia` do pedido é a chave de idempotência:
   * repetir o mesmo corpo devolve o mesmo documento, sem novo envio. A rejeição da autoridade não é erro: vem em
   * `estado` e `rejeicao`.
   *
   * O pedido usa as tags do leiaute com a unidade no nome: centavos (`_cents`) e partes por milhão (`_ppm`) inteiros,
   * quantidade em texto (`_dec`). O OpenAPI (`components.schemas.*.example`) traz um exemplo completo de cada transporte.
   * Os campos da v1 em texto decimal, que os transportes usavam, continuam aceitos, mas estão obsoletos.
   */
  emitirV2(
    modelo: ModeloV2,
    pedido: { referencia: string } & Record<string, unknown>,
  ): Promise<DocumentoV2> {
    return this.pedir<DocumentoV2>(`/v2/${modelo}/documentos`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": pedido.referencia },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v2/{modelo}/documentos/{referencia}` — estado com a prova, sem ir à autoridade. */
  documentoV2(modelo: ModeloV2, referencia: string): Promise<DocumentoV2> {
    return this.pedir<DocumentoV2>(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}`);
  }

  /** `POST /v2/{modelo}/documentos/{referencia}/reconsultar` — pergunta à autoridade; nunca reenvia. */
  reconsultarV2(modelo: ModeloV2, referencia: string): Promise<DocumentoV2> {
    return this.pedir<DocumentoV2>(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/reconsultar`, {
      method: "POST",
    });
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/xml` — o XML com a prova; sem ela é 409. */
  async xmlV2(modelo: ModeloV2, referencia: string): Promise<string> {
    const resposta = await this.obterBruto(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/xml`);
    return resposta.text();
  }

  /**
   * `POST /v2/{modelo}/previa` — papel de treino: o PDF do pedido da emissão, com a faixa SEM VALOR FISCAL. Nada é
   * transmitido, numerado nem gravado, e não precisa de certificado. `formato` é da NF-e e da NFC-e.
   */
  async previaV2(
    modelo: "nfe" | "nfce" | "nfse-nacional" | "cte" | "cteos" | "cte-simplificado" | "mdfe",
    pedido: Record<string, unknown>,
    opcoes: { formato?: "a4" | "simplificado" | "cupom"; largura?: "80" | "58" } = {},
  ): Promise<ArrayBuffer> {
    const consulta = new URLSearchParams(opcoes).toString();
    const resposta = await this.obterBruto(`/v2/${modelo}/previa${consulta ? `?${consulta}` : ""}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
    return resposta.arrayBuffer();
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/pdf` — a representação impressa; `largura` é a bobina da NFC-e. */
  async pdfV2(modelo: ModeloV2, referencia: string, largura?: "80" | "58"): Promise<ArrayBuffer> {
    const consulta = largura ? `?largura=${largura}` : "";
    const resposta = await this.obterBruto(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/pdf${consulta}`);
    return resposta.arrayBuffer();
  }

  /**
   * `POST /v2/{modelo}/documentos/{referencia}/eventos` — cancelamento, carta de correção, encerramento... (os tipos
   * de cada modelo estão em `GET /v2/capacidades`). Repetir a mesma `idempotencia` não reenvia; a exceção são
   * os eventos de `dados` tipado da NF-e e da NFC-e (conciliação financeira, entrega, ator interessado e os cancelamentos) em
   * `situacao_incerta`: repetir devolve a resposta já gravada ou, sem ela, reenvia o mesmo evento na mesma sequência. Com o
   * mesmo pedido ainda em andamento, a resposta é 409 `IDEMPOTENCIA_EM_ANDAMENTO`.
   */
  pedirEventoV2(
    modelo: ModeloV2,
    referencia: string,
    evento: { tipo: string; idempotencia: string; dados?: Record<string, unknown> },
  ): Promise<EventoV2> {
    return this.pedir<EventoV2>(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(evento),
    });
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/eventos` — linha do tempo, com prova e recusas. */
  eventosV2(modelo: ModeloV2, referencia: string): Promise<EventoV2[]> {
    return this.pedir<EventoV2[]>(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos`);
  }

  /** `POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — decide o evento incerto. */
  reconsultarEventoV2(
    modelo: ModeloV2,
    referencia: string,
    idempotencia: string,
  ): Promise<EventoV2> {
    return this.pedir<EventoV2>(
      `/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`,
      { method: "POST" },
    );
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — o evento com o protocolo. */
  async xmlEventoV2(
    modelo: ModeloV2,
    referencia: string,
    tipo: string,
    sequencia = 1,
  ): Promise<string> {
    const resposta = await this.obterBruto(
      `/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${sequencia}/xml`,
    );
    return resposta.text();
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
  confirmarPagamento(referencia: string, dados?: { data_competencia?: string }): Promise<Venda> {
    return this.pedir<Venda>(`/v2/vendas/${encodeURIComponent(referencia)}/pagamento-confirmado`, {
      method: "POST",
      ...(dados ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(dados) } : {}),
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
    controles: ControleRecebidos[];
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
   * `POST /v2/recebidos/{chave}/manifestacao` — ciência, confirmação, desconhecimento ou não realizada (esta exige
   * `justificativa` de 15 a 255; no desconhecimento é opcional). Até 2 de cada tipo, e vale a última conclusiva;
   * repetir a que vale não transmite de novo.
   */
  manifestarRecebido(
    chave: string,
    pedido: {
      tipo: ManifestacaoRecebido;
      justificativa?: string;
      /** Decisão declarada, só com o tipo em 573: gasta a segunda e última sequência dele. */
      registrar_nova_sequencia?: boolean;
    },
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
    estado: "registrado" | "situacao_incerta";
    proxima_acao: string | null;
    nova_sequencia_declarada: boolean;
    prova_evento: Record<string, string | null>;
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
   * `POST /v2/recebidos/{chave}/eventos` — evento de quem recebeu o documento. CT-e, do tomador: `desacordo` (610110,
   * `dados.observacao`) ou `cancelamento_desacordo` (610111, `dados.protocolo_desacordo`). NF-e, do destinatário ou do
   * transportador: `ator_interessado` (110150, `dados.autXML`, `tpAutorizacao`, `ufAutor`). Idempotente pela `idempotencia`.
   */
  pedirEventoRecebido(
    chave: string,
    pedido: {
      tipo: "desacordo" | "cancelamento_desacordo" | "ator_interessado";
      idempotencia: string;
      dados: Record<string, unknown>;
    },
    escopo: EscopoRecebido = {},
  ): Promise<EventoV2> {
    const sufixo = this.escopoRecebido(escopo);
    return this.pedir<EventoV2>(`/v2/recebidos/${encodeURIComponent(chave)}/eventos${sufixo}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v2/recebidos/{chave}/eventos` — o que o tenant registrou sobre o recebido (manifestação, ator interessado, desacordo), com prova. */
  eventosRecebido(
    chave: string,
    escopo: EscopoRecebido = {},
  ): Promise<
    {
      tipo: string;
      tipo_evento: string;
      sequencia: number;
      estado: "registrado" | "rejeitado" | "situacao_incerta" | "nao_registrado";
      ambiente: "homologacao" | "producao";
      cstat: string | null;
      nova_sequencia_declarada: boolean;
      prova_evento: Record<string, string | null>;
    }[]
  > {
    const sufixo = this.escopoRecebido(escopo);
    return this.pedir(`/v2/recebidos/${encodeURIComponent(chave)}/eventos${sufixo}`);
  }

  /** `POST /v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar` — decide o evento incerto, sem reenviar. */
  reconsultarEventoRecebido(
    chave: string,
    idempotencia: string,
    escopo: EscopoRecebido = {},
  ): Promise<EventoV2> {
    const sufixo = this.escopoRecebido(escopo);
    return this.pedir<EventoV2>(
      `/v2/recebidos/${encodeURIComponent(chave)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar${sufixo}`,
      { method: "POST" },
    );
  }

  /** `GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml` — o evento com o protocolo. */
  async xmlEventoRecebido(
    chave: string,
    tipo: string,
    sequencia = 1,
    escopo: EscopoRecebido = {},
  ): Promise<string> {
    const sufixo = this.escopoRecebido(escopo);
    const resposta = await this.obterBruto(
      `/v2/recebidos/${encodeURIComponent(chave)}/eventos/${encodeURIComponent(tipo)}/${sequencia}/xml${sufixo}`,
    );
    return resposta.text();
  }

  /**
   * `POST /v1/bpe/emitir` — BP-e (modelo 63): confere, numera, gera, assina e transmite; com `contingencia`
   * (dhCont e xJust), gera off-line e não transmite.
   *
   * O corpo é o `BPeEmitirIn` do OpenAPI (tags do leiaute com sufixo `_cents`/`_ppm`). A `Idempotency-Key` (8 a 120
   * caracteres) é obrigatória: repetir a **mesma** chave com o mesmo corpo devolve o mesmo bilhete (`ja_existia:
   * true`) sem reenviar, e a mesma chave com outro corpo é `IDEMPOTENCIA_CONFLITO`. Depois de uma queda
   * (`AUTORIZADOR_INACESSIVEL`), consulte o bilhete antes de repetir. Estado com prova: `POST /v2/bpe/documentos`.
   */
  emitirBpe(pedido: Record<string, unknown>, idempotencyKey: string): Promise<BPeOut> {
    return this.pedir<BPeOut>("/v1/bpe/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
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

  /** `POST /v1/bpe/{chave}/consultar` — consulta o BP-e no autorizador e completa a prova. */
  consultarBpe(chave: string): Promise<BPeOut> {
    return this.pedir<BPeOut>(`/v1/bpe/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/bpe/{chave}/eventos` — cancelamento, não embarque, alteração de poltrona, excesso de bagagem,
   * vinculação do pagamento (e o cancelamento dela) ou fornecimento não realizado. */
  eventoBpe(chave: string, tipo: TipoEventoBPe, dados: Record<string, unknown>): Promise<EventoBPeOut> {
    return this.pedir<EventoBPeOut>(`/v1/bpe/${encodeURIComponent(chave)}/eventos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tipo, dados }),
    });
  }

  /**
   * `POST /v1/bpe-tm/emitir` e `POST /v1/bpe-ta/emitir` — BP-e TM ou TA: confere, numera (a numeração é a do BP-e
   * normal), gera, assina e transmite ao serviço da variante. O corpo é o `PedidoIn` da variante no OpenAPI; a
   * `Idempotency-Key` é obrigatória e se comporta como em `emitirBpe`.
   */
  emitirBpeVariante(
    variante: VarianteBPe,
    pedido: Record<string, unknown>,
    idempotencyKey: string,
  ): Promise<BPeOut> {
    return this.pedir<BPeOut>(`/v1/${variante}/emitir`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/bpe-tm/{chave}/consultar` e `POST /v1/bpe-ta/{chave}/consultar`. */
  consultarBpeVariante(variante: VarianteBPe, chave: string): Promise<BPeOut> {
    return this.pedir<BPeOut>(`/v1/${variante}/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/bpe-tm/{chave}/eventos` e `POST /v1/bpe-ta/{chave}/eventos`: o TM aceita cancelamento e vinculação do
   * pagamento; o TA, cancelamento, não embarque, fornecimento não realizado e vinculação do pagamento. */
  eventoBpeVariante(
    variante: VarianteBPe,
    chave: string,
    tipo: TipoEventoBPe,
    dados: Record<string, unknown>,
  ): Promise<EventoBPeOut> {
    return this.pedir<EventoBPeOut>(`/v1/${variante}/${encodeURIComponent(chave)}/eventos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tipo, dados }),
    });
  }

  /** `GET /v1/bpe/status` — status do serviço do autorizador do BP-e da UF (BPeStatusServico). */
  statusBpe(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<Record<string, unknown>> {
    const parametros = new URLSearchParams({ uf, ambiente });
    return this.pedir(`/v1/bpe/status?${parametros.toString()}`);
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

  private async obterBruto(caminho: string, init: RequestInit = {}): Promise<Response> {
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
 * 506 rotas públicas do contrato, uma por método. GERADO a partir do `openapi.json`.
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

  /** `POST /v1/bpe` — Gera e assina um BP-e em homologação (não transmite) */
  postV1Bpe(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe`, opcoes);
  }

  /** `POST /v1/bpe-ta` — Gera e assina um BP-e TA em homologação (não transmite) */
  postV1BpeTa(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe-ta`, opcoes);
  }

  /** `POST /v1/bpe-ta/emitir` — Emite BP-e TA: confere, numera, gera, assina, valida, transmite e grava o protocolo */
  postV1BpeTaEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe-ta/emitir`, opcoes);
  }

  /** `GET /v1/bpe-ta/{chave}` — Situação gravada do BP-e TA */
  getV1BpeTaPorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe-ta/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/bpe-ta/{chave}/consultar` — Consulta a situação do BP-e TA no autorizador e completa a prova */
  postV1BpeTaPorChaveConsultar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe-ta/${encodeURIComponent(chave)}/consultar`, opcoes);
  }

  /** `GET /v1/bpe-ta/{chave}/dabpe` — DABPE em PDF (Anexo II do MOC); sem protocolo, com a marca de sem valor fiscal */
  getV1BpeTaPorChaveDabpe(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe-ta/${encodeURIComponent(chave)}/dabpe`, opcoes);
  }

  /** `GET /v1/bpe-ta/{chave}/eventos` — Eventos do BP-e TA gravados aqui, com a prova (procEventoBPe) quando houver */
  getV1BpeTaPorChaveEventos(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe-ta/${encodeURIComponent(chave)}/eventos`, opcoes);
  }

  /** `POST /v1/bpe-ta/{chave}/eventos` — Registra evento do BP-e TA (ajuste_bpe_ta, cancelamento, cancelamento_confirmacao_embarque, cancelamento_vinculacao, confirmacao_embarque, fornecimento_nao_realizado, nao_embarque, vinculacao_pagamento) e grava o procEventoBPe */
  postV1BpeTaPorChaveEventos(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe-ta/${encodeURIComponent(chave)}/eventos`, opcoes);
  }

  /** `GET /v1/bpe-ta/{chave}/protocolo` — protBPe: a prova de autorização do BP-e TA (o pacote oficial não traz XSD do processado) */
  getV1BpeTaPorChaveProtocolo(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe-ta/${encodeURIComponent(chave)}/protocolo`, opcoes);
  }

  /** `GET /v1/bpe-ta/{chave}/xml-assinado` — BPeTA assinado, como foi transmitido */
  getV1BpeTaPorChaveXmlAssinado(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe-ta/${encodeURIComponent(chave)}/xml-assinado`, opcoes);
  }

  /** `POST /v1/bpe-tm` — Gera e assina um BP-e TM em homologação (não transmite) */
  postV1BpeTm(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe-tm`, opcoes);
  }

  /** `POST /v1/bpe-tm/emitir` — Emite BP-e TM: confere, numera, gera, assina, valida, transmite e grava o protocolo */
  postV1BpeTmEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe-tm/emitir`, opcoes);
  }

  /** `GET /v1/bpe-tm/{chave}` — Situação gravada do BP-e TM */
  getV1BpeTmPorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe-tm/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/bpe-tm/{chave}/consultar` — Consulta a situação do BP-e TM no autorizador e completa a prova */
  postV1BpeTmPorChaveConsultar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe-tm/${encodeURIComponent(chave)}/consultar`, opcoes);
  }

  /** `GET /v1/bpe-tm/{chave}/eventos` — Eventos do BP-e TM gravados aqui, com a prova (procEventoBPe) quando houver */
  getV1BpeTmPorChaveEventos(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe-tm/${encodeURIComponent(chave)}/eventos`, opcoes);
  }

  /** `POST /v1/bpe-tm/{chave}/eventos` — Registra evento do BP-e TM (cancelamento, cancelamento_vinculacao, vinculacao_pagamento) e grava o procEventoBPe */
  postV1BpeTmPorChaveEventos(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe-tm/${encodeURIComponent(chave)}/eventos`, opcoes);
  }

  /** `GET /v1/bpe-tm/{chave}/xml` — XML autorizado do BP-e TM com o protocolo (bpeTMProc) */
  getV1BpeTmPorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe-tm/${encodeURIComponent(chave)}/xml`, opcoes);
  }

  /** `POST /v1/bpe/emitir` — Emite BP-e: confere, numera, gera, assina, valida, transmite e grava o protocolo */
  postV1BpeEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe/emitir`, opcoes);
  }

  /** `GET /v1/bpe/status` — Status do serviço do autorizador do BP-e da UF (BPeStatusServico, MOC §4.3) */
  getV1BpeStatus(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe/status`, opcoes);
  }

  /** `GET /v1/bpe/{chave}` — Situação gravada do BP-e (sem ir ao autorizador) */
  getV1BpePorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/bpe/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento, eventos) */
  postV1BpePorChaveConsultar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe/${encodeURIComponent(chave)}/consultar`, opcoes);
  }

  /** `GET /v1/bpe/{chave}/dabpe` — DABPE em PDF; sem protocolo, com a marca de sem valor fiscal (ou de contingência) */
  getV1BpePorChaveDabpe(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe/${encodeURIComponent(chave)}/dabpe`, opcoes);
  }

  /** `GET /v1/bpe/{chave}/eventos` — Eventos do BP-e gravados aqui, com a prova (procEventoBPe) quando houver */
  getV1BpePorChaveEventos(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe/${encodeURIComponent(chave)}/eventos`, opcoes);
  }

  /** `POST /v1/bpe/{chave}/eventos` — Registra evento do BP-e (110111, 110115, 110116, 110117, 110300, 110301 ou 112140) e grava o procEventoBPe */
  postV1BpePorChaveEventos(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/bpe/${encodeURIComponent(chave)}/eventos`, opcoes);
  }

  /** `GET /v1/bpe/{chave}/xml` — XML autorizado com o protocolo (bpeProc) */
  getV1BpePorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/bpe/${encodeURIComponent(chave)}/xml`, opcoes);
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

  /** `GET /v1/consumidor/tenants/{tenant_id}/chaves` — Chaves da empresa: a principal e as adicionais, sem segredo */
  getV1ConsumidorTenantsPorTenantIdChaves(tenant_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/chaves`, opcoes);
  }

  /** `POST /v1/consumidor/tenants/{tenant_id}/chaves` — Cria uma chave adicional da empresa, sem tocar nas que já existem */
  postV1ConsumidorTenantsPorTenantIdChaves(tenant_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/chaves`, opcoes);
  }

  /** `DELETE /v1/consumidor/tenants/{tenant_id}/chaves/{chave_id}` — Revoga uma chave adicional da empresa; as outras continuam valendo */
  deleteV1ConsumidorTenantsPorTenantIdChavesPorChaveId(tenant_id: string | number, chave_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/chaves/${encodeURIComponent(chave_id)}`, opcoes);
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

  /** `POST /v1/consumidor/tenants/{tenant_id}/rotacionar-chave` — Troca a chave principal da empresa sem a atual (perdida, vencida ou revogada) */
  postV1ConsumidorTenantsPorTenantIdRotacionarChave(tenant_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/rotacionar-chave`, opcoes);
  }

  /** `GET /v1/consumidor/tenants/{tenant_id}/uso/documentos` — Documentos por mês de uma empresa do consumidor (dono ou vinculado com leitura) */
  getV1ConsumidorTenantsPorTenantIdUsoDocumentos(tenant_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/tenants/${encodeURIComponent(tenant_id)}/uso/documentos`, opcoes);
  }

  /** `GET /v1/consumidor/uso` — Requisições autenticadas por dia, tenant e operação (leitura/escrita) */
  getV1ConsumidorUso(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/uso`, opcoes);
  }

  /** `GET /v1/consumidor/uso/documentos` — Documentos por mês das empresas do consumidor (dono ou vinculado com leitura) */
  getV1ConsumidorUsoDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/consumidor/uso/documentos`, opcoes);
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

  /** `GET /v1/contingencia/{chave}/representacao` — DANFE, DANFE NFC-e, DACTE, DACTE OS, DAMDFE, DANFE-COM, DANF3E, DANFAG, DANFGas ou DABPE do documento em contingência */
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

  /** `POST /v1/dce` — Gera e assina uma DC-e em homologação (não transmite) */
  postV1Dce(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/dce`, opcoes);
  }

  /** `POST /v1/dce/emitir` — Emite a DC-e: confere, numera, gera, assina, valida, transmite e grava o protocolo */
  postV1DceEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/dce/emitir`, opcoes);
  }

  /** `GET /v1/dce/status` — Status do serviço do Ambiente Nacional da DCe (DCeStatusServico, sem efeito no banco) */
  getV1DceStatus(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/dce/status`, opcoes);
  }

  /** `GET /v1/dce/{chave}` — Situação gravada da DC-e (sem ir ao autorizador) */
  getV1DcePorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/dce/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/dce/{chave}/cancelar` — Cancela a DC-e (evento 110111, sequência 1) e grava o procEventoDCe */
  postV1DcePorChaveCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/dce/${encodeURIComponent(chave)}/cancelar`, opcoes);
  }

  /** `POST /v1/dce/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento) */
  postV1DcePorChaveConsultar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/dce/${encodeURIComponent(chave)}/consultar`, opcoes);
  }

  /** `GET /v1/dce/{chave}/dace` — DACE em PDF (completa ou resumida); sem protocolo, com a marca de sem valor fiscal ou de contingência */
  getV1DcePorChaveDace(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/dce/${encodeURIComponent(chave)}/dace`, opcoes);
  }

  /** `GET /v1/dce/{chave}/xml` — XML autorizado com o protocolo (dceProc) */
  getV1DcePorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/dce/${encodeURIComponent(chave)}/xml`, opcoes);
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

  /** `GET /v1/emissoes/{invoice_id}/danfse` — DANFSe (PDF) gerado do XML autorizado */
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

  /** `POST /v1/integra-contador/consultas` — Consulta um serviço do Integra Contador (procurações, regime, DEFIS, MEI...) */
  postV1IntegraContadorConsultas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integra-contador/consultas`, opcoes);
  }

  /** `GET /v1/integra-contador/consumo` — Consumo da janela atual contra o teto e o orçamento (consulte antes de gastar) */
  getV1IntegraContadorConsumo(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/integra-contador/consumo`, opcoes);
  }

  /** `POST /v1/integra-contador/emissoes` — Gera guia ou documento (DAS do MEI, CCMEI, DAS de excesso) com idempotência e prova */
  postV1IntegraContadorEmissoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integra-contador/emissoes`, opcoes);
  }

  /** `GET /v1/integra-contador/operacoes/{operacao_id}` — Situação e prova de uma declaração ou guia */
  getV1IntegraContadorOperacoesPorOperacaoId(operacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/integra-contador/operacoes/${encodeURIComponent(operacao_id)}`, opcoes);
  }

  /** `POST /v1/integra-contador/operacoes/{operacao_id}/reconciliar` — Decide a operação sem desfecho consultando a Receita; nunca reenvia */
  postV1IntegraContadorOperacoesPorOperacaoIdReconciliar(operacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integra-contador/operacoes/${encodeURIComponent(operacao_id)}/reconciliar`, opcoes);
  }

  /** `POST /v1/integra-contador/pgdasd/das` — Gera o DAS (mensal, cobrança, processo ou avulso) com idempotência e prova */
  postV1IntegraContadorPgdasdDas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integra-contador/pgdasd/das`, opcoes);
  }

  /** `GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato` — Extrato do DAS, em PDF base64 (CONSEXTRATO16) */
  getV1IntegraContadorPgdasdDasPorNumeroDasExtrato(numero_das: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/integra-contador/pgdasd/das/${encodeURIComponent(numero_das)}/extrato`, opcoes);
  }

  /** `GET /v1/integra-contador/pgdasd/declaracoes` — Índice das declarações e DAS do PGDAS-D por ano-calendário ou período (CONSDECLARACAO13) */
  getV1IntegraContadorPgdasdDeclaracoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/integra-contador/pgdasd/declaracoes`, opcoes);
  }

  /** `POST /v1/integra-contador/pgdasd/declaracoes` — Transmite a declaração do PGDAS-D (original ou retificadora) com confirmação e idempotência */
  postV1IntegraContadorPgdasdDeclaracoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integra-contador/pgdasd/declaracoes`, opcoes);
  }

  /** `POST /v1/integra-contador/pgdasd/declaracoes/calculo` — Valores devidos pela Receita sem transmitir (TRANSDECLARACAO11 com indicadorTransmissao=false) */
  postV1IntegraContadorPgdasdDeclaracoesCalculo(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integra-contador/pgdasd/declaracoes/calculo`, opcoes);
  }

  /** `GET /v1/integra-contador/pgdasd/declaracoes/ultima` — Última declaração e recibo do período, em PDF base64 (CONSULTIMADECREC14) */
  getV1IntegraContadorPgdasdDeclaracoesUltima(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/integra-contador/pgdasd/declaracoes/ultima`, opcoes);
  }

  /** `GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}` — Declaração e recibo pelo número, em PDF base64 (CONSDECREC15) */
  getV1IntegraContadorPgdasdDeclaracoesPorNumeroDeclaracao(numero_declaracao: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/integra-contador/pgdasd/declaracoes/${encodeURIComponent(numero_declaracao)}`, opcoes);
  }

  /** `POST /v1/integra-contador/procuradores/termo` — Envia o termo de autorização do procurador (ENVIOXMLASSINADO81) e guarda o token selado */
  postV1IntegraContadorProcuradoresTermo(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integra-contador/procuradores/termo`, opcoes);
  }

  /** `POST /v1/integra-contador/transmissoes` — Transmite declaração ou opção (DEFIS, regime, DASN-SIMEI, benefício do MEI) com confirmação */
  postV1IntegraContadorTransmissoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/integra-contador/transmissoes`, opcoes);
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

  /** `PUT /v1/me/config-fiscal` — Cria ou atualiza a configuração fiscal de um prestador num município */
  putV1MeConfigFiscal(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/config-fiscal`, opcoes);
  }

  /** `GET /v1/me/exportacao` — Exporta os dados do tenant (portabilidade) */
  getV1MeExportacao(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/exportacao`, opcoes);
  }

  /** `GET /v1/me/integra-contador/credencial` — Diz se a credencial do Integra Contador está configurada e de qual contratante (sem segredo) */
  getV1MeIntegraContadorCredencial(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/integra-contador/credencial`, opcoes);
  }

  /** `PUT /v1/me/integra-contador/credencial` — Grava (ou troca) a credencial do contrato do Integra Contador; consumer key e secret nunca voltam */
  putV1MeIntegraContadorCredencial(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/integra-contador/credencial`, opcoes);
  }

  /** `DELETE /v1/me/integra-contador/credencial` — Apaga a credencial do Integra Contador; idempotente */
  deleteV1MeIntegraContadorCredencial(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/me/integra-contador/credencial`, opcoes);
  }

  /** `GET /v1/me/integra-contador/limites` — Teto e orçamento do Integra Contador definidos pelo dono */
  getV1MeIntegraContadorLimites(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/integra-contador/limites`, opcoes);
  }

  /** `PUT /v1/me/integra-contador/limites` — Define o teto de requisições e o orçamento do Integra Contador em produção (D37, só o dono) */
  putV1MeIntegraContadorLimites(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/integra-contador/limites`, opcoes);
  }

  /** `GET /v1/me/logos/{documento}` — Dados do logotipo do emitente (a imagem não volta) */
  getV1MeLogosPorDocumento(documento: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/logos/${encodeURIComponent(documento)}`, opcoes);
  }

  /** `PUT /v1/me/logos/{documento}` — Guarda ou troca o logotipo do emitente que sai nos impressos */
  putV1MeLogosPorDocumento(documento: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/logos/${encodeURIComponent(documento)}`, opcoes);
  }

  /** `DELETE /v1/me/logos/{documento}` — Remove o logotipo do emitente; idempotente */
  deleteV1MeLogosPorDocumento(documento: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/me/logos/${encodeURIComponent(documento)}`, opcoes);
  }

  /** `GET /v1/me/produtores-rurais` — Séries de emitente pessoa física do tenant */
  getV1MeProdutoresRurais(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/produtores-rurais`, opcoes);
  }

  /** `PUT /v1/me/produtores-rurais/{serie}` — Amarra a série 920-969 do tenant a um emitente pessoa física (CPF, UF e IE de produtor) */
  putV1MeProdutoresRuraisPorSerie(serie: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v1/me/produtores-rurais/${encodeURIComponent(serie)}`, opcoes);
  }

  /** `DELETE /v1/me/produtores-rurais/{serie}` — Desfaz o vínculo da série ainda não numerada com o emitente pessoa física; idempotente */
  deleteV1MeProdutoresRuraisPorSerie(serie: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("DELETE", `/v1/me/produtores-rurais/${encodeURIComponent(serie)}`, opcoes);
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

  /** `GET /v1/me/uso/documentos` — Documentos da empresa por mês, modelo, direção, ambiente e estado */
  getV1MeUsoDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/me/uso/documentos`, opcoes);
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

  /** `POST /v1/nf3e/emitir` — Emite a NF3e: numera, confere, assina, valida no XSD, transmite e grava a prova */
  postV1Nf3eEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nf3e/emitir`, opcoes);
  }

  /** `GET /v1/nf3e/{chave}` — Situação da NF3e gravada neste tenant */
  getV1Nf3ePorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nf3e/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/nf3e/{chave}/cancelar` — Cancela a NF3e autorizada (evento 110111) */
  postV1Nf3ePorChaveCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nf3e/${encodeURIComponent(chave)}/cancelar`, opcoes);
  }

  /** `POST /v1/nf3e/{chave}/consultar` — Consulta a NF3e no autorizador (NF3eConsulta) e grava o veredito com prova; nunca reenvia */
  postV1Nf3ePorChaveConsultar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nf3e/${encodeURIComponent(chave)}/consultar`, opcoes);
  }

  /** `GET /v1/nf3e/{chave}/pdf` — DANF3E gerado do XML guardado (sem prova, com a marca de sem valor fiscal) */
  getV1Nf3ePorChavePdf(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nf3e/${encodeURIComponent(chave)}/pdf`, opcoes);
  }

  /** `GET /v1/nf3e/{chave}/xml` — XML da NF3e gravada (nf3eProc quando autorizada; o assinado quando não) */
  getV1Nf3ePorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nf3e/${encodeURIComponent(chave)}/xml`, opcoes);
  }

  /** `POST /v1/nfag` — Gera e assina uma NFAg em homologação (não transmite) */
  postV1Nfag(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfag`, opcoes);
  }

  /** `POST /v1/nfag/emitir` — Emite NFAg: confere, numera, gera, assina, valida, transmite e grava o protocolo */
  postV1NfagEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfag/emitir`, opcoes);
  }

  /** `GET /v1/nfag/status-servico` — Status do serviço de autorização da NFAg na UF (NFAgStatusServico, MOC §4.4) */
  getV1NfagStatusServico(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfag/status-servico`, opcoes);
  }

  /** `GET /v1/nfag/{chave}` — Situação gravada da NFAg (sem ir ao autorizador) */
  getV1NfagPorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfag/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/nfag/{chave}/cancelar` — Cancela a NFAg (evento 110111, sequência 1) e grava o procEventoNFAg */
  postV1NfagPorChaveCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfag/${encodeURIComponent(chave)}/cancelar`, opcoes);
  }

  /** `POST /v1/nfag/{chave}/cancelar-vinculacao` — Cancela uma vinculação de pagamento registrada (evento 110301, NT 2026.001 v1.01 §4) */
  postV1NfagPorChaveCancelarVinculacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfag/${encodeURIComponent(chave)}/cancelar-vinculacao`, opcoes);
  }

  /** `POST /v1/nfag/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento) */
  postV1NfagPorChaveConsultar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfag/${encodeURIComponent(chave)}/consultar`, opcoes);
  }

  /** `GET /v1/nfag/{chave}/danfag` — DANFAG em PDF; sem protocolo, com a marca de sem valor fiscal */
  getV1NfagPorChaveDanfag(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfag/${encodeURIComponent(chave)}/danfag`, opcoes);
  }

  /** `POST /v1/nfag/{chave}/vincular-pagamento` — Vincula pagamentos à NFAg autorizada (evento 110300, NT 2026.001 v1.01 §3) */
  postV1NfagPorChaveVincularPagamento(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfag/${encodeURIComponent(chave)}/vincular-pagamento`, opcoes);
  }

  /** `GET /v1/nfag/{chave}/xml` — XML autorizado com o protocolo (nfagProc) */
  getV1NfagPorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfag/${encodeURIComponent(chave)}/xml`, opcoes);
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

  /** `GET /v1/nfce/{chave}/situacao` — Consulta a situação da NFC-e modelo 65 na SEFAZ */
  getV1NfcePorChaveSituacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfce/${encodeURIComponent(chave)}/situacao`, opcoes);
  }

  /** `POST /v1/nfcom` — Gera e assina uma NFCom em homologação (não transmite) */
  postV1Nfcom(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfcom`, opcoes);
  }

  /** `POST /v1/nfcom/emitir` — Emite NFCom: confere, numera, gera, assina, valida, transmite e grava o protocolo */
  postV1NfcomEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfcom/emitir`, opcoes);
  }

  /** `GET /v1/nfcom/status-servico` — Status do serviço de autorização da NFCom na UF (NFComStatusServico; não emite) */
  getV1NfcomStatusServico(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfcom/status-servico`, opcoes);
  }

  /** `GET /v1/nfcom/{chave}` — Situação gravada da NFCom (sem ir ao autorizador) */
  getV1NfcomPorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfcom/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/nfcom/{chave}/cancelar` — Cancela a NFCom (evento 110111, sequência 1) e grava o procEventoNFCom */
  postV1NfcomPorChaveCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfcom/${encodeURIComponent(chave)}/cancelar`, opcoes);
  }

  /** `POST /v1/nfcom/{chave}/cancelar-vinculacao` — Cancela uma vinculação de pagamento registrada (evento 110301, NT NFCom 2026.001 v1.01 §4) */
  postV1NfcomPorChaveCancelarVinculacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfcom/${encodeURIComponent(chave)}/cancelar-vinculacao`, opcoes);
  }

  /** `POST /v1/nfcom/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento) */
  postV1NfcomPorChaveConsultar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfcom/${encodeURIComponent(chave)}/consultar`, opcoes);
  }

  /** `GET /v1/nfcom/{chave}/danfecom` — DANFE-COM em PDF; sem protocolo, com a marca de sem valor fiscal */
  getV1NfcomPorChaveDanfecom(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfcom/${encodeURIComponent(chave)}/danfecom`, opcoes);
  }

  /** `POST /v1/nfcom/{chave}/vincular-pagamento` — Vincula pagamentos à NFCom autorizada (evento 110300, NT NFCom 2026.001 v1.01 §3) */
  postV1NfcomPorChaveVincularPagamento(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfcom/${encodeURIComponent(chave)}/vincular-pagamento`, opcoes);
  }

  /** `GET /v1/nfcom/{chave}/xml` — XML autorizado com o protocolo (nfcomProc) */
  getV1NfcomPorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfcom/${encodeURIComponent(chave)}/xml`, opcoes);
  }

  /** `POST /v1/nfe/dfe/consultar` — Consulta a distribuição DF-e no Ambiente Nacional e grava o que voltou */
  postV1NfeDfeConsultar(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfe/dfe/consultar`, opcoes);
  }

  /** `GET /v1/nfe/dfe/controle` — Último NSU, lacunas e intervalos pulados; lacunas vazias não provam que nada falta */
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

  /** `GET /v1/nfe/{chave}/situacao` — Consulta a situação da NF-e na SEFAZ */
  getV1NfePorChaveSituacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfe/${encodeURIComponent(chave)}/situacao`, opcoes);
  }

  /** `POST /v1/nfgas` — Gera e assina uma NFGás em homologação (não transmite) */
  postV1Nfgas(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfgas`, opcoes);
  }

  /** `POST /v1/nfgas/emitir` — Emite NFGás: confere, numera, gera, assina, valida, transmite e grava o protocolo */
  postV1NfgasEmitir(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfgas/emitir`, opcoes);
  }

  /** `GET /v1/nfgas/status-servico` — Status do serviço de autorização da NFGás na UF (NFGasStatusServico, MOC §4.4) */
  getV1NfgasStatusServico(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfgas/status-servico`, opcoes);
  }

  /** `GET /v1/nfgas/{chave}` — Situação gravada da NFGás (sem ir ao autorizador) */
  getV1NfgasPorChave(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfgas/${encodeURIComponent(chave)}`, opcoes);
  }

  /** `POST /v1/nfgas/{chave}/cancelar` — Cancela a NFGás (evento 110111, sequência 1) e grava o procEventoNFGas */
  postV1NfgasPorChaveCancelar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfgas/${encodeURIComponent(chave)}/cancelar`, opcoes);
  }

  /** `POST /v1/nfgas/{chave}/cancelar-vinculacao` — Cancela uma vinculação de pagamento registrada (evento 110301, NT 2026.001 v1.01 §4) */
  postV1NfgasPorChaveCancelarVinculacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfgas/${encodeURIComponent(chave)}/cancelar-vinculacao`, opcoes);
  }

  /** `POST /v1/nfgas/{chave}/consultar` — Consulta a situação no autorizador e completa a prova (protocolo, cancelamento) */
  postV1NfgasPorChaveConsultar(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfgas/${encodeURIComponent(chave)}/consultar`, opcoes);
  }

  /** `GET /v1/nfgas/{chave}/danfgas` — DANFGas em PDF; sem protocolo, com a marca de sem valor fiscal */
  getV1NfgasPorChaveDanfgas(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfgas/${encodeURIComponent(chave)}/danfgas`, opcoes);
  }

  /** `POST /v1/nfgas/{chave}/vincular-pagamento` — Vincula pagamentos à NFGás autorizada (evento 110300, NT 2026.001 v1.01 §3) */
  postV1NfgasPorChaveVincularPagamento(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/nfgas/${encodeURIComponent(chave)}/vincular-pagamento`, opcoes);
  }

  /** `GET /v1/nfgas/{chave}/xml` — XML autorizado com o protocolo (nfgasProc) */
  getV1NfgasPorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/nfgas/${encodeURIComponent(chave)}/xml`, opcoes);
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

  /** `GET /v1/tabelas/cclasstrib/{codigo}` — Consulta um cClassTrib do IBS e da CBS por data (IT 2025.002 v1.80) */
  getV1TabelasCclasstribPorCodigo(codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/cclasstrib/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `GET /v1/tabelas/cest` — Busca CEST por código, NCM ou descrição (só vigente) */
  getV1TabelasCest(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/cest`, opcoes);
  }

  /** `GET /v1/tabelas/cest/{codigo}` — Consulta um CEST por código (inclui revogado, com a flag) */
  getV1TabelasCestPorCodigo(codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/cest/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `GET /v1/tabelas/cfop` — Busca CFOP por código ou descrição (só vigente) */
  getV1TabelasCfop(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/cfop`, opcoes);
  }

  /** `GET /v1/tabelas/cfop/{codigo}` — Consulta um CFOP por código (com vigência; inclui revogado, com a flag) */
  getV1TabelasCfopPorCodigo(codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/cfop/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `GET /v1/tabelas/imposto-seletivo/classificacoes` — Lista CST-IS e cClassTribIS vigentes na data */
  getV1TabelasImpostoSeletivoClassificacoes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/imposto-seletivo/classificacoes`, opcoes);
  }

  /** `GET /v1/tabelas/imposto-seletivo/classificacoes/{codigo}` — Consulta um cClassTribIS por código e data */
  getV1TabelasImpostoSeletivoClassificacoesPorCodigo(codigo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/imposto-seletivo/classificacoes/${encodeURIComponent(codigo)}`, opcoes);
  }

  /** `GET /v1/tabelas/imposto-seletivo/conferencia` — Confere CST-IS, cClassTribIS, NCM e documento contra as tabelas da data */
  getV1TabelasImpostoSeletivoConferencia(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/imposto-seletivo/conferencia`, opcoes);
  }

  /** `GET /v1/tabelas/imposto-seletivo/ncm/{ncm}` — Alíquotas do Imposto Seletivo do NCM, uma linha por EX da TIPI */
  getV1TabelasImpostoSeletivoNcmPorNcm(ncm: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tabelas/imposto-seletivo/ncm/${encodeURIComponent(ncm)}`, opcoes);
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

  /** `POST /v1/transportes/cte-os/{chave}/gtv` — Evento 110170 (informações da GTV), revogado pela NT CT-e 2023.001: EVENTO_REVOGADO; só a repetição do que já foi registrado devolve o gravado */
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

  /** `POST /v1/tributario/devolucao/calcular` — Tributos da devolução, total ou em partes, pelos valores da nota original */
  postV1TributarioDevolucaoCalcular(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/devolucao/calcular`, opcoes);
  }

  /** `GET /v1/tributario/grupos` — Lista os grupos de código disponíveis para uma tag */
  getV1TributarioGrupos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/tributario/grupos`, opcoes);
  }

  /** `POST /v1/tributario/regime/calcular` — Tributos do item por regime (Presumido, Real, Simples e MEI), com memória, fundamento e fontes */
  postV1TributarioRegimeCalcular(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/regime/calcular`, opcoes);
  }

  /** `POST /v1/tributario/simples/apuracao` — Apuração do Simples no mês: receita segregada, Fator R, sublimite, limite e valor por tributo */
  postV1TributarioSimplesApuracao(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/simples/apuracao`, opcoes);
  }

  /** `POST /v1/tributario/simples/previa` — Prévia do Simples Nacional: valor do mês e partilha por tributo, com memória e fontes */
  postV1TributarioSimplesPrevia(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/simples/previa`, opcoes);
  }

  /** `POST /v1/tributario/simular` — Pré-visualiza o documento: valores e tributos por item, com memória, antes de emitir */
  postV1TributarioSimular(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/simular`, opcoes);
  }

  /** `POST /v1/tributario/venda/calcular` — Tributos da venda inteira, prontos para o pedido /v2 da NF-e e da NFC-e */
  postV1TributarioVendaCalcular(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v1/tributario/venda/calcular`, opcoes);
  }

  /** `GET /v1/version` — Versão do serviço e do contrato */
  getV1Version(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v1/version`, opcoes);
  }

  /** `POST /v2/bpe-ta/documentos` — Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210) */
  postV2BpeTaDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/bpe-ta/documentos`, opcoes);
  }

  /** `GET /v2/bpe-ta/documentos/{referencia}` — Estado do BP-e com prova, sem ir à autoridade */
  getV2BpeTaDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-ta/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/bpe-ta/documentos/{referencia}/eventos` — Linha do tempo de eventos do BP-e com prova */
  getV2BpeTaDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-ta/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/bpe-ta/documentos/{referencia}/eventos` — Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041) */
  postV2BpeTaDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/bpe-ta/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `GET /v2/bpe-ta/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoBPe, ONB-052) */
  getV2BpeTaDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-ta/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/bpe-ta/documentos/{referencia}/pdf` — DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) */
  getV2BpeTaDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-ta/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `GET /v2/bpe-ta/documentos/{referencia}/protocolo` — protBPe: a prova de autorização do BP-e TA (o pacote oficial não traz XSD do processado) */
  getV2BpeTaDocumentosPorReferenciaProtocolo(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-ta/documentos/${encodeURIComponent(referencia)}/protocolo`, opcoes);
  }

  /** `POST /v2/bpe-ta/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia) */
  postV2BpeTaDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/bpe-ta/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/bpe-ta/documentos/{referencia}/xml-assinado` — BPeTA assinado, como foi transmitido */
  getV2BpeTaDocumentosPorReferenciaXmlAssinado(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-ta/documentos/${encodeURIComponent(referencia)}/xml-assinado`, opcoes);
  }

  /** `POST /v2/bpe-tm/documentos` — Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210) */
  postV2BpeTmDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/bpe-tm/documentos`, opcoes);
  }

  /** `GET /v2/bpe-tm/documentos/{referencia}` — Estado do BP-e com prova, sem ir à autoridade */
  getV2BpeTmDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-tm/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/bpe-tm/documentos/{referencia}/eventos` — Linha do tempo de eventos do BP-e com prova */
  getV2BpeTmDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-tm/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/bpe-tm/documentos/{referencia}/eventos` — Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041) */
  postV2BpeTmDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/bpe-tm/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `GET /v2/bpe-tm/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoBPe, ONB-052) */
  getV2BpeTmDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-tm/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `POST /v2/bpe-tm/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia) */
  postV2BpeTmDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/bpe-tm/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/bpe-tm/documentos/{referencia}/xml` — XML autorizado com o protocolo (bpeTMProc) */
  getV2BpeTmDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe-tm/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/bpe/documentos` — Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210) */
  postV2BpeDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/bpe/documentos`, opcoes);
  }

  /** `GET /v2/bpe/documentos/{referencia}` — Estado do BP-e com prova, sem ir à autoridade */
  getV2BpeDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/bpe/documentos/{referencia}/eventos` — Linha do tempo de eventos do BP-e com prova */
  getV2BpeDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/bpe/documentos/{referencia}/eventos` — Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041) */
  postV2BpeDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/bpe/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `GET /v2/bpe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoBPe, ONB-052) */
  getV2BpeDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/bpe/documentos/{referencia}/pdf` — DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) */
  getV2BpeDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/bpe/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia) */
  postV2BpeDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/bpe/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/bpe/documentos/{referencia}/xml` — XML autorizado com o protocolo (bpeProc) */
  getV2BpeDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/bpe/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `GET /v2/capacidades` — O que cada modelo faz no contrato v2, por UF, município, ambiente e data */
  getV2Capacidades(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/capacidades`, opcoes);
  }

  /** `POST /v2/cte-simplificado/documentos` — Emite CT-e Simplificado: numera, monta, assina, valida no XSD e transmite */
  postV2CteSimplificadoDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte-simplificado/documentos`, opcoes);
  }

  /** `GET /v2/cte-simplificado/documentos/{referencia}` — Estado do CT-e Simplificado com prova, sem ir à autoridade */
  getV2CteSimplificadoDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte-simplificado/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/cte-simplificado/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova */
  getV2CteSimplificadoDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte-simplificado/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/cte-simplificado/documentos/{referencia}/eventos` — Pede um evento do CT-e Simplificado, com prova: cancelamento, carta_correcao, registro_multimodal, comprovante_entrega, cancelamento_comprovante, insucesso_entrega, cancelamento_insucesso */
  postV2CteSimplificadoDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte-simplificado/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/cte-simplificado/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) */
  postV2CteSimplificadoDocumentosPorReferenciaEventosPorIdempotenciaReconsultar(referencia: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte-simplificado/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/cte-simplificado/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoCTe) */
  getV2CteSimplificadoDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte-simplificado/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/cte-simplificado/documentos/{referencia}/pdf` — Representação impressa do CT-e Simplificado; sem prova, com a marca de sem valor fiscal */
  getV2CteSimplificadoDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte-simplificado/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/cte-simplificado/documentos/{referencia}/reconsultar` — Consulta a autoridade pela chave do CT-e Simplificado e grava o veredito com prova (nunca reenvia) */
  postV2CteSimplificadoDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte-simplificado/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/cte-simplificado/documentos/{referencia}/xml` — XML autorizado com o protocolo (cteSimpProc); em contingência, o assinado */
  getV2CteSimplificadoDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte-simplificado/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/cte-simplificado/previa` — Papel de treino do CT-e Simplificado: o impresso do pedido, sem transmitir nem gravar */
  postV2CteSimplificadoPrevia(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte-simplificado/previa`, opcoes);
  }

  /** `POST /v2/cte/documentos` — Emite CT-e: numera, monta, assina, valida no XSD e transmite */
  postV2CteDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte/documentos`, opcoes);
  }

  /** `GET /v2/cte/documentos/{referencia}` — Estado do CT-e com prova, sem ir à autoridade */
  getV2CteDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/cte/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova */
  getV2CteDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/cte/documentos/{referencia}/eventos` — Pede um evento do CT-e, com prova: cancelamento, carta_correcao, registro_multimodal, comprovante_entrega, cancelamento_comprovante, insucesso_entrega, cancelamento_insucesso */
  postV2CteDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/cte/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) */
  postV2CteDocumentosPorReferenciaEventosPorIdempotenciaReconsultar(referencia: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/cte/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoCTe) */
  getV2CteDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/cte/documentos/{referencia}/pdf` — Representação impressa do CT-e; sem prova, com a marca de sem valor fiscal */
  getV2CteDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/cte/documentos/{referencia}/reconsultar` — Consulta a autoridade pela chave do CT-e e grava o veredito com prova (nunca reenvia) */
  postV2CteDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/cte/documentos/{referencia}/xml` — XML autorizado com o protocolo (cteProc); em contingência, o assinado */
  getV2CteDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cte/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/cte/previa` — Papel de treino do CT-e: o impresso do pedido, sem transmitir nem gravar */
  postV2CtePrevia(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cte/previa`, opcoes);
  }

  /** `POST /v2/cteos/documentos` — Emite CT-e OS: numera, monta, assina, valida no XSD e transmite */
  postV2CteosDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cteos/documentos`, opcoes);
  }

  /** `GET /v2/cteos/documentos/{referencia}` — Estado do CT-e OS com prova, sem ir à autoridade */
  getV2CteosDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cteos/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/cteos/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova */
  getV2CteosDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cteos/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/cteos/documentos/{referencia}/eventos` — Pede um evento do CT-e OS, com prova: cancelamento, carta_correcao, gtv */
  postV2CteosDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cteos/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/cteos/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) */
  postV2CteosDocumentosPorReferenciaEventosPorIdempotenciaReconsultar(referencia: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cteos/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/cteos/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoCTe) */
  getV2CteosDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cteos/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/cteos/documentos/{referencia}/pdf` — Representação impressa do CT-e OS; sem prova, com a marca de sem valor fiscal */
  getV2CteosDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cteos/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/cteos/documentos/{referencia}/reconsultar` — Consulta a autoridade pela chave do CT-e OS e grava o veredito com prova (nunca reenvia) */
  postV2CteosDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cteos/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/cteos/documentos/{referencia}/xml` — XML autorizado com o protocolo (cteOSProc); em contingência, o assinado */
  getV2CteosDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/cteos/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/cteos/previa` — Papel de treino do CT-e OS: o impresso do pedido, sem transmitir nem gravar */
  postV2CteosPrevia(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/cteos/previa`, opcoes);
  }

  /** `POST /v2/dce/documentos` — Emite a DC-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-180) */
  postV2DceDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/dce/documentos`, opcoes);
  }

  /** `GET /v2/dce/documentos/{referencia}` — Estado da DC-e com prova, sem ir à autoridade */
  getV2DceDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/dce/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/dce/documentos/{referencia}/eventos` — Linha do tempo de eventos da DC-e com prova */
  getV2DceDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/dce/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/dce/documentos/{referencia}/eventos` — Cancela a DC-e (110111) com prova; idempotente por `idempotencia` (ONB-040/041) */
  postV2DceDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/dce/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/dce/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) */
  postV2DceDocumentosPorReferenciaEventosPorIdempotenciaReconsultar(referencia: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/dce/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoDCe, ONB-052) */
  getV2DceDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/dce/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/dce/documentos/{referencia}/pdf` — DACE gerada do XML; sem prova, com a marca de sem valor fiscal (ONB-051) */
  getV2DceDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/dce/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/dce/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia) */
  postV2DceDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/dce/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/dce/documentos/{referencia}/xml` — XML autorizado com o protocolo (dceProc); em contingência, o assinado */
  getV2DceDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/dce/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/mdfe/documentos` — Emite MDF-e: numera, monta, assina, valida no XSD e transmite */
  postV2MdfeDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/mdfe/documentos`, opcoes);
  }

  /** `GET /v2/mdfe/documentos/{referencia}` — Estado do MDF-e com prova, sem ir à autoridade */
  getV2MdfeDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/mdfe/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/mdfe/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova */
  getV2MdfeDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/mdfe/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/mdfe/documentos/{referencia}/eventos` — Pede um evento do MDF-e, com prova: cancelamento, encerramento, inclusao_condutor, inclusao_dfe, pagamento_operacao, alteracao_pagamento */
  postV2MdfeDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/mdfe/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/mdfe/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) */
  postV2MdfeDocumentosPorReferenciaEventosPorIdempotenciaReconsultar(referencia: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/mdfe/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/mdfe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoMDFe) */
  getV2MdfeDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/mdfe/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/mdfe/documentos/{referencia}/pdf` — Representação impressa do MDF-e; sem prova, com a marca de sem valor fiscal */
  getV2MdfeDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/mdfe/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/mdfe/documentos/{referencia}/reconsultar` — Consulta a autoridade pela chave do MDF-e e grava o veredito com prova (nunca reenvia) */
  postV2MdfeDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/mdfe/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/mdfe/documentos/{referencia}/xml` — XML autorizado com o protocolo (mdfeProc); em contingência, o assinado */
  getV2MdfeDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/mdfe/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `GET /v2/mdfe/nao-encerrados` — MDF-e não encerrados do emitente, perguntados ao autorizador (só leitura) */
  getV2MdfeNaoEncerrados(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/mdfe/nao-encerrados`, opcoes);
  }

  /** `POST /v2/mdfe/previa` — Papel de treino do MDF-e: o impresso do pedido, sem transmitir nem gravar */
  postV2MdfePrevia(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/mdfe/previa`, opcoes);
  }

  /** `POST /v2/nf3e/documentos` — Emite a NF3e: confere, monta, assina, valida no XSD e transmite */
  postV2Nf3eDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nf3e/documentos`, opcoes);
  }

  /** `GET /v2/nf3e/documentos/{referencia}` — Estado da NF3e com prova, sem ir à autoridade */
  getV2Nf3eDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nf3e/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/nf3e/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova */
  getV2Nf3eDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nf3e/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/nf3e/documentos/{referencia}/eventos` — Pede o cancelamento (110111) da NF3e, com prova */
  postV2Nf3eDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nf3e/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) */
  postV2Nf3eDocumentosPorReferenciaEventosPorIdempotenciaReconsultar(referencia: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nf3e/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/nf3e/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNF3e) */
  getV2Nf3eDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nf3e/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/nf3e/documentos/{referencia}/pdf` — DANF3E gerado do XML; sem prova, com a marca de sem valor fiscal */
  getV2Nf3eDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nf3e/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/nf3e/documentos/{referencia}/reconsultar` — Consulta a autoridade (NF3eConsulta) e grava o veredito com prova (nunca reenvia) */
  postV2Nf3eDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nf3e/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/nf3e/documentos/{referencia}/xml` — XML autorizado com o protocolo (nf3eProc) */
  getV2Nf3eDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nf3e/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/nfag/documentos` — Emite a NFAg: confere, numera, monta, assina, valida no XSD e transmite (ONB-210) */
  postV2NfagDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfag/documentos`, opcoes);
  }

  /** `GET /v2/nfag/documentos/{referencia}` — Estado da NFAg com prova, sem ir à autoridade */
  getV2NfagDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfag/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/nfag/documentos/{referencia}/eventos` — Linha do tempo de eventos da NFAg com prova */
  getV2NfagDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfag/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/nfag/documentos/{referencia}/eventos` — Eventos do emitente da NFAg com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041) */
  postV2NfagDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfag/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `GET /v2/nfag/documentos/{referencia}/eventos-fisco` — Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFAg §3.6.2) */
  getV2NfagDocumentosPorReferenciaEventosFisco(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfag/documentos/${encodeURIComponent(referencia)}/eventos-fisco`, opcoes);
  }

  /** `GET /v2/nfag/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFAg, ONB-052) */
  getV2NfagDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfag/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/nfag/documentos/{referencia}/pdf` — DANFAG gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) */
  getV2NfagDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfag/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/nfag/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia) */
  postV2NfagDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfag/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/nfag/documentos/{referencia}/xml` — XML autorizado com o protocolo (nfagProc); em contingência, o assinado */
  getV2NfagDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfag/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `GET /v2/nfag/status-servico` — Status do serviço de autorização da NFAg na UF (NFAgStatusServico); simulação responde 107 */
  getV2NfagStatusServico(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfag/status-servico`, opcoes);
  }

  /** `GET /v2/nfce/credenciais/csc` — CSC configurados da NFC-e: só metadados (existe, idToken, datas) */
  getV2NfceCredenciaisCsc(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfce/credenciais/csc`, opcoes);
  }

  /** `PUT /v2/nfce/credenciais/csc` — Grava (ou troca) o CSC e o idToken da NFC-e de uma UF e ambiente; o CSC nunca volta */
  putV2NfceCredenciaisCsc(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v2/nfce/credenciais/csc`, opcoes);
  }

  /** `POST /v2/nfcom/documentos` — Emite a NFCom: confere, numera, monta, assina, valida no XSD e transmite (ONB-190) */
  postV2NfcomDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfcom/documentos`, opcoes);
  }

  /** `GET /v2/nfcom/documentos/{referencia}` — Estado da NFCom com prova, sem ir à autoridade */
  getV2NfcomDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfcom/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/nfcom/documentos/{referencia}/eventos` — Linha do tempo de eventos da NFCom com prova */
  getV2NfcomDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfcom/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/nfcom/documentos/{referencia}/eventos` — Eventos do emitente da NFCom com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041) */
  postV2NfcomDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfcom/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `GET /v2/nfcom/documentos/{referencia}/eventos-fisco` — Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFCom §3.6.2) */
  getV2NfcomDocumentosPorReferenciaEventosFisco(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfcom/documentos/${encodeURIComponent(referencia)}/eventos-fisco`, opcoes);
  }

  /** `GET /v2/nfcom/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFCom, ONB-052) */
  getV2NfcomDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfcom/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/nfcom/documentos/{referencia}/pdf` — DANFE-COM gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) */
  getV2NfcomDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfcom/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/nfcom/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia) */
  postV2NfcomDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfcom/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/nfcom/documentos/{referencia}/xml` — XML autorizado com o protocolo (nfcomProc); em contingência, o assinado */
  getV2NfcomDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfcom/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `GET /v2/nfcom/status-servico` — Status do serviço de autorização da NFCom na UF (NFComStatusServico); simulação responde 107 */
  getV2NfcomStatusServico(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfcom/status-servico`, opcoes);
  }

  /** `POST /v2/nfgas/documentos` — Emite a NFGás: confere, numera, monta, assina, valida no XSD e transmite (ONB-200) */
  postV2NfgasDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfgas/documentos`, opcoes);
  }

  /** `GET /v2/nfgas/documentos/{referencia}` — Estado da NFGás com prova, sem ir à autoridade */
  getV2NfgasDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfgas/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/nfgas/documentos/{referencia}/eventos` — Linha do tempo de eventos da NFGás com prova */
  getV2NfgasDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfgas/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/nfgas/documentos/{referencia}/eventos` — Eventos do emitente da NFGás com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041) */
  postV2NfgasDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfgas/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `GET /v2/nfgas/documentos/{referencia}/eventos-fisco` — Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFGás §3.6.2) */
  getV2NfgasDocumentosPorReferenciaEventosFisco(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfgas/documentos/${encodeURIComponent(referencia)}/eventos-fisco`, opcoes);
  }

  /** `GET /v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFGas, ONB-052) */
  getV2NfgasDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfgas/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/nfgas/documentos/{referencia}/pdf` — DANFGas gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) */
  getV2NfgasDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfgas/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/nfgas/documentos/{referencia}/reconsultar` — Consulta a autoridade agora e grava o veredito (nunca reenvia) */
  postV2NfgasDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfgas/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/nfgas/documentos/{referencia}/xml` — XML autorizado com o protocolo (nfgasProc); em contingência, o assinado */
  getV2NfgasDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfgas/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `GET /v2/nfgas/status-servico` — Status do serviço de autorização da NFGás na UF (NFGasStatusServico); simulação responde 107 */
  getV2NfgasStatusServico(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfgas/status-servico`, opcoes);
  }

  /** `POST /v2/nfse-municipal/documentos` — Emite a NFS-e municipal (ABRASF 2.04, GerarNfse): numera o RPS, assina, valida no XSD e transmite */
  postV2NfseMunicipalDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-municipal/documentos`, opcoes);
  }

  /** `GET /v2/nfse-municipal/documentos/{referencia}` — Estado da NFS-e municipal com prova, sem ir à prefeitura */
  getV2NfseMunicipalDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-municipal/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/nfse-municipal/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova */
  getV2NfseMunicipalDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-municipal/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/nfse-municipal/documentos/{referencia}/eventos` — Cancela a NFS-e municipal (CancelarNfse), com prova */
  postV2NfseMunicipalDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-municipal/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/nfse-municipal/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Pergunta ao município se a NFS-e está cancelada e grava o veredito (nunca reenvia) */
  postV2NfseMunicipalDocumentosPorReferenciaEventosPorIdempotenciaReconsultar(referencia: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-municipal/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/nfse-municipal/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do retorno do cancelamento, como o município o devolveu */
  getV2NfseMunicipalDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-municipal/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/nfse-municipal/documentos/{referencia}/pdf` — Recusado: o padrão ABRASF 2.04 não define a representação impressa da NFS-e */
  getV2NfseMunicipalDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-municipal/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/nfse-municipal/documentos/{referencia}/reconsultar` — Pergunta ao município pelo RPS e grava o veredito com prova (nunca reenvia) */
  postV2NfseMunicipalDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-municipal/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `POST /v2/nfse-municipal/documentos/{referencia}/substituicao` — Substitui a NFS-e autorizada por outra (SubstituirNfse): cancela a antiga e gera a nova */
  postV2NfseMunicipalDocumentosPorReferenciaSubstituicao(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-municipal/documentos/${encodeURIComponent(referencia)}/substituicao`, opcoes);
  }

  /** `GET /v2/nfse-municipal/documentos/{referencia}/xml` — XML da NFS-e municipal autorizada (CompNfse) */
  getV2NfseMunicipalDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-municipal/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/nfse-municipal/lotes` — Envia um lote de RPS (RecepcionarLoteRps); cada item é um documento com a referência dele */
  postV2NfseMunicipalLotes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-municipal/lotes`, opcoes);
  }

  /** `GET /v2/nfse-municipal/lotes/{referencia}` — Situação do lote e de cada documento, sem ir à prefeitura */
  getV2NfseMunicipalLotesPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-municipal/lotes/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `POST /v2/nfse-municipal/lotes/{referencia}/reconsultar` — Pergunta ao município pelo lote (ConsultarLoteRps) e grava o desfecho de cada documento */
  postV2NfseMunicipalLotesPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-municipal/lotes/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/nfse-municipal/series/{serie}` — Próximo número, último autorizado e lacunas da série do RPS */
  getV2NfseMunicipalSeriesPorSerie(serie: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-municipal/series/${encodeURIComponent(serie)}`, opcoes);
  }

  /** `POST /v2/nfse-nacional/documentos` — Emite a NFS-e nacional: numera a DPS, monta, assina, valida no XSD e transmite à SEFIN */
  postV2NfseNacionalDocumentos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-nacional/documentos`, opcoes);
  }

  /** `GET /v2/nfse-nacional/documentos/{referencia}` — Estado da NFS-e com prova, sem ir à autoridade */
  getV2NfseNacionalDocumentosPorReferencia(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-nacional/documentos/${encodeURIComponent(referencia)}`, opcoes);
  }

  /** `GET /v2/nfse-nacional/documentos/{referencia}/eventos` — Linha do tempo de eventos com prova */
  getV2NfseNacionalDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-nacional/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/nfse-nacional/documentos/{referencia}/eventos` — Pede um evento da NFS-e, com prova: cancelamento, confirmação ou rejeição do prestador */
  postV2NfseNacionalDocumentosPorReferenciaEventos(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-nacional/documentos/${encodeURIComponent(referencia)}/eventos`, opcoes);
  }

  /** `POST /v2/nfse-nacional/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — Pergunta à SEFIN por um evento incerto e grava o veredito com prova (nunca reenvia) */
  postV2NfseNacionalDocumentosPorReferenciaEventosPorIdempotenciaReconsultar(referencia: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-nacional/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/nfse-nacional/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — XML do evento da NFS-e como a SEFIN o devolveu */
  getV2NfseNacionalDocumentosPorReferenciaEventosPorTipoPorSequenciaXml(referencia: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-nacional/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `GET /v2/nfse-nacional/documentos/{referencia}/pdf` — DANFSe gerado do XML autorizado */
  getV2NfseNacionalDocumentosPorReferenciaPdf(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-nacional/documentos/${encodeURIComponent(referencia)}/pdf`, opcoes);
  }

  /** `POST /v2/nfse-nacional/documentos/{referencia}/reconsultar` — Pergunta à SEFIN pela DPS e grava o veredito com prova (nunca reenvia) */
  postV2NfseNacionalDocumentosPorReferenciaReconsultar(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-nacional/documentos/${encodeURIComponent(referencia)}/reconsultar`, opcoes);
  }

  /** `POST /v2/nfse-nacional/documentos/{referencia}/substituicao` — Substitui a NFS-e autorizada por uma nova, com referência própria (DPS com `subst`) */
  postV2NfseNacionalDocumentosPorReferenciaSubstituicao(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-nacional/documentos/${encodeURIComponent(referencia)}/substituicao`, opcoes);
  }

  /** `GET /v2/nfse-nacional/documentos/{referencia}/xml` — XML da NFS-e autorizada */
  getV2NfseNacionalDocumentosPorReferenciaXml(referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-nacional/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/nfse-nacional/previa` — Papel de treino: o DANFSe do pedido, sem transmitir nem gravar */
  postV2NfseNacionalPrevia(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/nfse-nacional/previa`, opcoes);
  }

  /** `GET /v2/nfse-nacional/series/{serie}` — Próximo número, último autorizado e lacunas da série da DPS */
  getV2NfseNacionalSeriesPorSerie(serie: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/nfse-nacional/series/${encodeURIComponent(serie)}`, opcoes);
  }

  /** `GET /v2/pendentes` — O que o motor ainda não fechou: documentos v2 pendentes, em processamento ou incertos, e a contingência */
  getV2Pendentes(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/pendentes`, opcoes);
  }

  /** `GET /v2/preflight` — O que falta para emitir: certificado, CSC, credenciamento, cadastro municipal, série, ambiente */
  getV2Preflight(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/preflight`, opcoes);
  }

  /** `GET /v2/recebidos` — Documentos recebidos, um por chave, em ordem de NSU, com cursor, filtros e lacunas */
  getV2Recebidos(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos`, opcoes);
  }

  /** `POST /v2/recebidos/configurar` — Informa o último NSU que o interessado já recebeu em outro sistema */
  postV2RecebidosConfigurar(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/recebidos/configurar`, opcoes);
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

  /** `GET /v2/recebidos/{chave}/eventos` — Eventos que o tenant registrou sobre o documento recebido (manifestação, ator interessado, desacordo), com prova */
  getV2RecebidosPorChaveEventos(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos/${encodeURIComponent(chave)}/eventos`, opcoes);
  }

  /** `POST /v2/recebidos/{chave}/eventos` — Evento de quem recebeu o documento, com prova: desacordo (610110) e cancelamento do desacordo (610111) do tomador do CT-e; ator interessado (110150) do destinatário ou do transportador da NF-e */
  postV2RecebidosPorChaveEventos(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/recebidos/${encodeURIComponent(chave)}/eventos`, opcoes);
  }

  /** `POST /v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar` — Consulta no autorizador o desfecho do evento de quem recebeu o documento e grava a prova (nunca reenvia) */
  postV2RecebidosPorChaveEventosPorIdempotenciaReconsultar(chave: string | number, idempotencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/recebidos/${encodeURIComponent(chave)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`, opcoes);
  }

  /** `GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml` — XML do evento com o protocolo (procEventoNFe ou procEventoCTe), com ETag e X-Sha256 */
  getV2RecebidosPorChaveEventosPorTipoPorSequenciaXml(chave: string | number, tipo: string | number, sequencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos/${encodeURIComponent(chave)}/eventos/${encodeURIComponent(tipo)}/${encodeURIComponent(sequencia)}/xml`, opcoes);
  }

  /** `POST /v2/recebidos/{chave}/manifestacao` — Manifestação do destinatário sobre a NF-e recebida (ciência, confirmação, desconhecimento, não realizada) */
  postV2RecebidosPorChaveManifestacao(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/recebidos/${encodeURIComponent(chave)}/manifestacao`, opcoes);
  }

  /** `GET /v2/recebidos/{chave}/pdf` — DANFE, DAMDFE, DACTE ou DACTE OS do documento recebido, gerado do XML completo; só resumo é 409 (nunca PDF em branco) */
  getV2RecebidosPorChavePdf(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos/${encodeURIComponent(chave)}/pdf`, opcoes);
  }

  /** `GET /v2/recebidos/{chave}/xml` — XML completo (nfeProc, mdfeProc, cteProc, cteSimpProc, cteOSProc) recebido, com ETag e X-Sha256; só resumo é 409 */
  getV2RecebidosPorChaveXml(chave: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/recebidos/${encodeURIComponent(chave)}/xml`, opcoes);
  }

  /** `GET /v2/transportador/credenciais` — RNTRC, TAF e registro estadual configurados por CNPJ: só metadados */
  getV2TransportadorCredenciais(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/transportador/credenciais`, opcoes);
  }

  /** `PUT /v2/transportador/credenciais` — Grava (ou troca) o RNTRC, o TAF ou o registro estadual de um CNPJ; o número nunca volta */
  putV2TransportadorCredenciais(opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("PUT", `/v2/transportador/credenciais`, opcoes);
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

  /** `POST /v2/{modelo}/documentos/{referencia}/eventos` — Pede um evento (cancelamento, cancelamento por substituição, carta de correção, conciliação financeira, insucesso na entrega, ator interessado, comprovante de entrega, prorrogação da suspensão do ICMS, vinculação de pagamento e o cancelamento dela) com prova */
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

  /** `POST /v2/{modelo}/documentos/{referencia}/regularizar` — Regulariza agora o documento emitido em contingência, com a mesma chave (o worker faz o mesmo sozinho) */
  postV2PorModeloDocumentosPorReferenciaRegularizar(modelo: string | number, referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}/regularizar`, opcoes);
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/xml` — XML autorizado com o protocolo (nfeProc); em contingência, o assinado */
  getV2PorModeloDocumentosPorReferenciaXml(modelo: string | number, referencia: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/documentos/${encodeURIComponent(referencia)}/xml`, opcoes);
  }

  /** `POST /v2/{modelo}/importacoes` — Envia o CSV ou TXT e devolve a prévia por linha; nada é emitido */
  postV2PorModeloImportacoes(modelo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/importacoes`, opcoes);
  }

  /** `GET /v2/{modelo}/importacoes/{importacao_id}` — Progresso da importação: linhas por situação e documentos por estado */
  getV2PorModeloImportacoesPorImportacaoId(modelo: string | number, importacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/importacoes/${encodeURIComponent(importacao_id)}`, opcoes);
  }

  /** `POST /v2/{modelo}/importacoes/{importacao_id}/cancelar` — Cancela as linhas ainda não enviadas, ou descarta a prévia */
  postV2PorModeloImportacoesPorImportacaoIdCancelar(modelo: string | number, importacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/importacoes/${encodeURIComponent(importacao_id)}/cancelar`, opcoes);
  }

  /** `POST /v2/{modelo}/importacoes/{importacao_id}/confirmar` — Confirma a prévia, uma vez só: as linhas válidas vão para a fila do worker */
  postV2PorModeloImportacoesPorImportacaoIdConfirmar(modelo: string | number, importacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/importacoes/${encodeURIComponent(importacao_id)}/confirmar`, opcoes);
  }

  /** `GET /v2/{modelo}/importacoes/{importacao_id}/linhas` — Resultado por linha: situação, motivo e documento */
  getV2PorModeloImportacoesPorImportacaoIdLinhas(modelo: string | number, importacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/importacoes/${encodeURIComponent(importacao_id)}/linhas`, opcoes);
  }

  /** `GET /v2/{modelo}/importacoes/{importacao_id}/recusadas` — CSV das linhas sem nota, com o motivo, pronto para corrigir e reenviar */
  getV2PorModeloImportacoesPorImportacaoIdRecusadas(modelo: string | number, importacao_id: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("GET", `/v2/${encodeURIComponent(modelo)}/importacoes/${encodeURIComponent(importacao_id)}/recusadas`, opcoes);
  }

  /** `POST /v2/{modelo}/inutilizacoes` — Inutiliza uma faixa de numeração, idempotente por referência, com prova */
  postV2PorModeloInutilizacoes(modelo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/inutilizacoes`, opcoes);
  }

  /** `POST /v2/{modelo}/previa` — Papel de treino: o DANFE ou o cupom do pedido, sem transmitir nem gravar */
  postV2PorModeloPrevia(modelo: string | number, opcoes: OpcoesRota = {}): Promise<unknown> {
    return this.#chamar("POST", `/v2/${encodeURIComponent(modelo)}/previa`, opcoes);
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
