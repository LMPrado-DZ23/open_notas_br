# Requisitos ONB do DZ23 e os testes que os citam

> Gerado por `python -m scripts.gerar_mapa_onb`. Não editar à mão: o `--check` reprova id atendido sem teste,
> citação de id inexistente e esta página desatualizada.

81 requisitos: 19 atendidos, 36 parciais, 21 faltando, 4 em construção e 1 externos.
35 ids citados por algum teste.

## Mapa

| ONB | Estado | Testes que citam | Observação ou o que falta |
|---|---|---|---|
| ONB-001 | parcial | — | `docs/integrations/dz23.md` e `docs/ENTREGA-DZ23.md` continuam escritos à mão, sem gate |
| ONB-002 | atendido | `tests/test_nf3e_contrato_v2.py::TestCatalogo::test_onb_002_version_declara_o_leiaute_da_nf3e`<br>`tests/test_trava_de_dependencias.py::test_onb_002_imagem_recebe_o_commit_do_build` | — |
| ONB-003 | parcial | `tests/test_bpe_v2.py::TestRotasGenericas::test_onb_003_rotas_sem_motor_do_bpe_recusam_e_capacidades_listam`<br>`tests/test_contrato_v2_transportes.py::test_onb_003_041_capacidades_dizem_o_que_o_motor_faz`<br>`tests/test_dce_v2.py::TestRotasGenericas::test_onb_003_rotas_sem_motor_da_dce_recusam_e_capacidades_listam`<br>`tests/test_nf3e_contrato_v2.py::TestCatalogo::test_onb_003_capacidades_lista_nf3e_com_motor`<br>`tests/test_nf3e_contrato_v2.py::TestCatalogo::test_onb_003_conteudo_fiscal_e_imutavel`<br>`tests/test_nfcom_v2.py::TestRotasGenericas::test_onb_003_rotas_sem_motor_da_nfcom_recusam_e_capacidades_listam` | `/v2/capacidades` sem `uf`, `municipio` e `data`; NFS-e, CT-e e MDF-e respondem 501 |
| ONB-010 | atendido | `tests/test_onb_requisitos_pela_rota.py::test_onb_010_nunca_escolhe_cst_cfop_aliquota_nem_base_pedido_sem_eles_e_recusado`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_010_nunca_troca_numero_que_veio_recusa_com_o_esperado_e_nao_corrige`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_010_o_caminho_v2_nao_chama_o_motor_tributario`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_010_onb_011_onb_012_nfce_valores_unidades_e_tags_do_pedido_chegam_ao_xml`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_010_onb_011_onb_012_onb_015_nfce_pedido_fora_do_contrato_e_recusado_sem_gravar`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_010_valores_e_tributos_do_pedido_chegam_ao_autorizador_sem_troca` | NF-e e NFC-e |
| ONB-011 | atendido | `tests/test_onb_requisitos_pela_rota.py::test_onb_010_onb_011_onb_012_nfce_valores_unidades_e_tags_do_pedido_chegam_ao_xml`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_010_onb_011_onb_012_onb_015_nfce_pedido_fora_do_contrato_e_recusado_sem_gravar`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_011_data_e_hora_vao_em_iso_8601_com_fuso_e_sem_fuso_e_recusada`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_011_numero_fora_da_escala_do_pedido_e_recusado_sem_arredondar`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_011_unidades_do_pedido_viram_as_casas_do_leiaute_no_xml` | NF-e e NFC-e |
| ONB-012 | atendido | `tests/test_onb_requisitos_pela_rota.py::test_onb_010_onb_011_onb_012_nfce_valores_unidades_e_tags_do_pedido_chegam_ao_xml`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_010_onb_011_onb_012_onb_015_nfce_pedido_fora_do_contrato_e_recusado_sem_gravar`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_012_campo_fora_do_padrao_tag_mais_sufixo_e_recusado_nao_ignorado`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_012_nome_do_campo_e_a_tag_do_leiaute_mais_o_sufixo_da_unidade` | NF-e e NFC-e |
| ONB-013 | atendido | `tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_013_conferencia_recusa_sem_gravar`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_013_xsd_recusa_com_regra_leiaute` | NF-e e NFC-e |
| ONB-014 | falta | — | é da NFS-e, que não tem motor no `/v2` |
| ONB-015 | atendido | `tests/test_onb_requisitos_pela_rota.py::test_onb_010_onb_011_onb_012_onb_015_nfce_pedido_fora_do_contrato_e_recusado_sem_gravar`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_015_calculo_e_guardado_e_devolvido_igual_sem_ser_interpretado`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_015_nfce_calculo_e_devolvido_igual_na_emissao_e_na_leitura`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_015_todo_pedido_leva_os_tres_campos_do_calculo` | NF-e e NFC-e |
| ONB-020 | atendido | `tests/test_bpe_v2.py::TestIdempotencia::test_onb_020_mesma_referencia_mesmo_corpo_devolve_o_mesmo`<br>`tests/test_bpe_v2.py::TestIdempotencia::test_onb_020_outro_corpo_e_conflito_e_cabecalho_divergente`<br>`tests/test_contrato_v2_nfse.py::test_onb_020_031_032_emite_com_prova_xml_e_danfse`<br>`tests/test_contrato_v2_transportes.py::test_onb_020_030_031_032_emite_com_prova_e_le_de_volta`<br>`tests/test_contrato_v2_transportes.py::test_onb_020_cabecalho_diferente_da_referencia`<br>`tests/test_dce_v2.py::TestIdempotencia::test_onb_020_mesma_referencia_mesmo_corpo_devolve_o_mesmo`<br>`tests/test_dce_v2.py::TestIdempotencia::test_onb_020_outro_corpo_e_conflito_e_cabecalho_divergente`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_020_cabecalho_divergente`<br>`tests/test_nfcom_v2.py::TestIdempotencia::test_onb_020_mesma_referencia_mesmo_corpo_devolve_o_mesmo`<br>`tests/test_nfcom_v2.py::TestIdempotencia::test_onb_020_outro_corpo_e_conflito_e_cabecalho_divergente` | NF-e e NFC-e |
| ONB-021 | atendido | `tests/test_bpe_v2.py::TestIdempotencia::test_onb_021_onb_022_rejeitada_e_substituida_reaproveitando_o_numero`<br>`tests/test_bpe_v2.py::TestIdempotencia::test_onb_021_substituicao_invalida`<br>`tests/test_contrato_v2_nfse.py::test_onb_021_nao_consta_encerra_so_depois_da_janela`<br>`tests/test_contrato_v2_nfse.py::test_onb_021_repeticao_conflito_e_simultaneas`<br>`tests/test_contrato_v2_transportes.py::test_onb_021_duas_requisicoes_simultaneas_enviam_uma_vez`<br>`tests/test_contrato_v2_transportes.py::test_onb_021_nao_consta_so_vale_depois_que_a_emissao_terminou`<br>`tests/test_contrato_v2_transportes.py::test_onb_021_reconsulta_sem_resposta_ou_de_outra_chave_nao_muda_nada`<br>`tests/test_contrato_v2_transportes.py::test_onb_021_repeticao_devolve_o_mesmo_e_outro_corpo_e_conflito`<br>`tests/test_contrato_v2_transportes.py::test_onb_021_substitui_referencia_inexistente_ou_viva`<br>`tests/test_dce_v2.py::TestIdempotencia::test_onb_021_onb_022_rejeitada_e_substituida_reaproveitando_o_numero`<br>`tests/test_dce_v2.py::TestIdempotencia::test_onb_021_substituicao_invalida`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_021_022_substituicao_reaproveita_o_numero`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_021_mesma_referencia_mesmo_corpo_nao_retransmite`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_021_mesma_referencia_outro_corpo_e_409`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_021_nao_consta_vira_erro_envio_e_pode_ser_substituida`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_021_substituicao_de_autorizada_ou_inexistente`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_021_timeout_fica_incerto_e_reconsulta`<br>`tests/test_nfcom_v2.py::TestIdempotencia::test_onb_021_onb_022_rejeitada_e_substituida_reaproveitando_o_numero`<br>`tests/test_nfcom_v2.py::TestIdempotencia::test_onb_021_substituicao_invalida` | NF-e e NFC-e |
| ONB-022 | atendido | `tests/test_bpe_v2.py::TestIdempotencia::test_onb_021_onb_022_rejeitada_e_substituida_reaproveitando_o_numero`<br>`tests/test_bpe_v2.py::TestIdempotencia::test_onb_022_outra_serie_nao_reaproveita`<br>`tests/test_contrato_v2_transportes.py::test_onb_022_030_duplicidade_e_incerta_e_o_539_prende_o_numero`<br>`tests/test_contrato_v2_transportes.py::test_onb_022_033_rejeicao_e_estado_e_a_nova_tentativa_reusa_o_numero`<br>`tests/test_contrato_v2_transportes.py::test_onb_022_numero_que_o_autorizador_guarda_nao_volta`<br>`tests/test_contrato_v2_transportes.py::test_onb_022_outra_serie_nao_herda_o_numero`<br>`tests/test_contrato_v2_transportes.py::test_onb_022_recusa_local_devolve_o_numero_e_a_referencia`<br>`tests/test_dce_v2.py::TestIdempotencia::test_onb_021_onb_022_rejeitada_e_substituida_reaproveitando_o_numero`<br>`tests/test_dce_v2.py::TestIdempotencia::test_onb_022_outra_serie_nao_reaproveita`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_022_fault_que_a_reconsulta_acha_autorizada`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_022_fault_so_libera_o_numero_depois_do_217`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_022_substituicao_de_erro_envio_sem_documento_reserva_numero`<br>`tests/test_nfag_v2.py::TestEmissao::test_onb_022_rejeitada_e_substituida_reaproveita_o_numero`<br>`tests/test_nfcom_v2.py::TestIdempotencia::test_onb_021_onb_022_rejeitada_e_substituida_reaproveitando_o_numero`<br>`tests/test_nfcom_v2.py::TestIdempotencia::test_onb_022_outra_serie_nao_reaproveita`<br>`tests/test_nfgas_v2.py::TestEmissao::test_onb_022_rejeitada_e_substituida_reaproveita_o_numero` | NF-e e NFC-e |
| ONB-023 | atendido | `tests/test_contrato_v2_transportes.py::test_onb_023_numero_e_chave_sao_do_servico`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_023_substituicao_de_outra_serie_e_recusada` | NF-e e NFC-e |
| ONB-030 | parcial | `tests/test_bpe_v2.py::TestSemRespostaEReconsulta::test_onb_030_sem_resposta_fica_incerta_e_reconsulta_resolve`<br>`tests/test_contrato_v2_nfse.py::test_onb_030_timeout_incerto_e_a_reconsulta_acha_a_nota`<br>`tests/test_contrato_v2_transportes.py::test_onb_030_lote_em_processamento`<br>`tests/test_contrato_v2_transportes.py::test_onb_030_processando_em_voo_nao_vira_erro_com_217`<br>`tests/test_contrato_v2_transportes.py::test_onb_030_soap_fault_nao_saiu_e_o_numero_volta`<br>`tests/test_contrato_v2_transportes.py::test_onb_030_timeout_e_incerto_e_a_reconsulta_acha_a_prova`<br>`tests/test_dce_v2.py::TestSemRespostaEReconsulta::test_onb_030_sem_resposta_fica_incerta_e_reconsulta_resolve`<br>`tests/test_nfcom_v2.py::TestSemRespostaEReconsulta::test_onb_030_sem_resposta_fica_incerta_e_reconsulta_resolve` | `em_contingencia`, `cancelamento_pendente` e `encerrado` nunca são gravados |
| ONB-031 | atendido | `tests/test_bpe_v2.py::TestEmissaoComProva::test_onb_190_onb_031_simulacao_autoriza_com_prova_de_15_digitos`<br>`tests/test_bpe_v2.py::test_onb_031_prova_exige_nprot_de_15_digitos`<br>`tests/test_contrato_v2_nfse.py::test_onb_031_prova_incompleta_e_incerta`<br>`tests/test_contrato_v2_nfse.py::test_onb_031_toda_situacao_do_tstat_e_de_nota_gerada`<br>`tests/test_contrato_v2_nfse.py::test_onb_031_xml_que_nao_prova_o_evento_fica_incerto`<br>`tests/test_contrato_v2_transportes.py::test_onb_031_100_sem_protocolo_nao_e_autorizado`<br>`tests/test_contrato_v2_transportes.py::test_onb_031_duplicidade_do_evento_nao_e_prova`<br>`tests/test_contrato_v2_transportes.py::test_onb_031_pedido_direto_com_631_fica_incerto`<br>`tests/test_contrato_v2_transportes.py::test_onb_031_prova_da_consulta_que_nao_e_deste_evento_nao_vale`<br>`tests/test_contrato_v2_transportes.py::test_onb_031_prova_incompleta_no_gravado_e_incerta`<br>`tests/test_dce_v2.py::TestEmissaoComProva::test_onb_190_onb_031_simulacao_autoriza_com_prova_de_16_digitos`<br>`tests/test_dce_v2.py::test_onb_031_prova_exige_nprot_de_16_digitos`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_031_cstat_100_sem_protocolo_fica_incerto`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_031_homologacao_autorizada_com_prova_completa`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_031_protocolo_de_outra_nota_fica_incerto_sem_prova`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_031_reconsulta_traz_autorizacao_e_cancelamento`<br>`tests/test_nfcom_v2.py::TestEmissaoComProva::test_onb_190_onb_031_simulacao_autoriza_com_prova_de_16_digitos`<br>`tests/test_nfcom_v2.py::test_onb_031_prova_exige_nprot_de_16_digitos` | modelos 55 e 65 |
| ONB-032 | atendido | `tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_032_reconsulta_de_estado_final_nao_vai_a_autoridade` | modelos 55 e 65 |
| ONB-033 | atendido | `tests/test_contrato_v2_nfse.py::test_onb_033_121_rejeicao_e_estado_e_aceita_substituta`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_033_rejeicao_e_estado_com_texto_literal`<br>`tests/test_nfag_v2.py::TestEmissao::test_onb_033_sem_resposta_fica_incerta_e_reconsulta_217_vira_erro_envio`<br>`tests/test_nfgas_v2.py::TestEmissao::test_onb_033_sem_resposta_fica_incerta_e_reconsulta_217_vira_erro_envio` | modelos 55 e 65 |
| ONB-040 | parcial | `tests/test_bpe_v2.py::TestEventos::test_onb_040_041_052_cancelamento_com_prova_e_xml_do_evento`<br>`tests/test_contrato_v2_nfse.py::test_onb_040_122_cancelamento_com_xml_por_rota`<br>`tests/test_contrato_v2_nfse.py::test_onb_040_cancelamento_provado_so_pela_reconsulta`<br>`tests/test_contrato_v2_nfse.py::test_onb_040_certificado_ausente_no_evento`<br>`tests/test_contrato_v2_nfse.py::test_onb_040_dados_fora_do_leiaute_nao_ficam_na_linha_do_tempo`<br>`tests/test_contrato_v2_nfse.py::test_onb_040_evento_incerto_provado_ou_negado_pela_consulta`<br>`tests/test_contrato_v2_nfse.py::test_onb_040_evento_rejeitado`<br>`tests/test_contrato_v2_nfse.py::test_onb_040_recusas_locais_nao_prendem_a_idempotencia`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_041_052_eventos_com_prova_xml_e_linha_do_tempo`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_cancelamento_com_prova_cancela_o_documento`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_conflito_tipo_inexistente_e_dados_invalidos`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_consulta_prova_antes_da_resposta_do_envio`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_dados_fora_do_leiaute_nao_ficam_na_linha_do_tempo`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_dois_pedidos_simultaneos_do_mesmo_evento`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_duas_reconsultas_do_evento_ao_mesmo_tempo`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_evento_incerto_e_provado_pela_consulta`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_evento_ja_registrado_pela_v1_nao_e_reenviado`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_evento_listado_sem_prova_nao_libera_o_reenvio`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_evento_rejeitado_e_a_recusa_aparece_na_lista`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_nao_registrado_so_depois_da_transmissao_e_a_mesma_chave_volta`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_queda_entre_a_prova_e_o_registro_do_v2`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_reconsulta_decide_enquanto_o_envio_espera`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_reconsulta_do_evento_sem_resposta_valida`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_recusa_local_do_servico_nao_prende_a_idempotencia`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_resposta_que_chega_depois_da_decisao_nao_a_muda`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_sequencia_ocupada_por_outra_origem_nao_prende_o_pedido`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_soap_fault_no_evento_libera_a_chave`<br>`tests/test_dce_v2.py::TestEventos::test_onb_040_041_052_cancelamento_com_prova_e_xml_do_evento`<br>`tests/test_nf3e_contrato_v2.py::TestEventos::test_onb_040_052_cancelamento_com_prova_e_xml_por_rota`<br>`tests/test_nf3e_contrato_v2.py::TestEventos::test_onb_040_duplicidade_fica_incerta_e_nao_consta_vira_nao_registrado`<br>`tests/test_nf3e_contrato_v2.py::TestEventos::test_onb_040_evento_em_documento_nao_autorizado`<br>`tests/test_nf3e_contrato_v2.py::TestEventos::test_onb_040_incerto_reconsultado_vira_registrado`<br>`tests/test_nfag_v2.py::TestEventos::test_onb_040_052_cancelamento_com_prova_e_xml`<br>`tests/test_nfcom_v2.py::TestEventos::test_onb_040_041_052_cancelamento_com_prova_e_xml_do_evento`<br>`tests/test_nfgas_v2.py::TestEventos::test_onb_040_052_cancelamento_com_prova_e_xml` | sem estado `processando` no evento |
| ONB-041 | parcial | `tests/test_bpe_v2.py::TestEventos::test_onb_041_evento_fora_do_modelo_e_estado`<br>`tests/test_contrato_v2_nfse.py::test_onb_041_manifestacao_do_prestador`<br>`tests/test_dce_v2.py::TestEventos::test_onb_041_evento_fora_do_modelo_e_estado`<br>`tests/test_nf3e_contrato_v2.py::TestEventos::test_onb_041_evento_inexistente`<br>`tests/test_nfcom_v2.py::TestEventos::test_onb_041_evento_fora_do_modelo_e_estado` | faltam os eventos dos outros modelos |
| ONB-042 | parcial | `tests/test_contrato_v2_transportes.py::test_onb_042_operacao_que_o_modelo_nao_tem_e_409`<br>`tests/test_nf3e_contrato_v2.py::TestCatalogo::test_onb_042_operacao_que_a_nf3e_nao_tem_e_409` | inutilização no `/v2` sem a data da NT 2023.002 |
| ONB-043 | falta | `tests/test_contingencia_cte.py::test_onb_043_contingencia_do_cte_pelo_v2`<br>`tests/test_contrato_v2_transportes.py::test_onb_043_142_173_offline_fica_em_contingencia_ate_a_regularizacao`<br>`tests/test_contrato_v2_transportes.py::test_onb_043_contingencia_por_modelo` | contingência só no `/v1`; `contingencia_transmitida: False` fixo no `/v2` |
| ONB-050 | parcial | `tests/test_bpe_v2.py::TestEmissaoComProva::test_onb_050_xml_com_protocolo_valido_no_xsd_e_etag`<br>`tests/test_contrato_v2_transportes.py::test_onb_050_051_xml_e_pdf_com_hash`<br>`tests/test_dce_v2.py::TestEmissaoComProva::test_onb_050_xml_com_protocolo_valido_no_xsd_e_etag`<br>`tests/test_nf3e_contrato_v2.py::TestLeitura::test_onb_050_xml_so_com_prova`<br>`tests/test_nfcom_v2.py::TestEmissaoComProva::test_onb_050_xml_com_protocolo_valido_no_xsd_e_etag` | estados de contingência e `encerrado` não existem |
| ONB-051 | parcial | `tests/test_bpe_v2.py::TestEmissaoComProva::test_onb_051_pdf_dabpe_com_marca_de_simulacao_e_304`<br>`tests/test_contrato_v2_transportes.py::test_onb_051_pdf_sem_xml_e_xml_ilegivel`<br>`tests/test_dce_v2.py::TestEmissaoComProva::test_onb_051_pdf_dace_com_marca_de_simulacao_e_304`<br>`tests/test_nf3e_contrato_v2.py::TestLeitura::test_onb_051_pdf_de_xml_quebrado_e_409`<br>`tests/test_nf3e_contrato_v2.py::TestLeitura::test_onb_051_pdf_sem_xml_e_409`<br>`tests/test_nfcom_v2.py::TestEmissaoComProva::test_onb_051_pdf_danfecom_com_marca_de_simulacao_e_304` | estados de contingência e `encerrado` não existem |
| ONB-052 | parcial | `tests/test_contrato_v2_nfse.py::test_onb_052_xml_de_cada_sequencia`<br>`tests/test_contrato_v2_nfse.py::test_onb_052_xml_grande_e_servido_inteiro`<br>`tests/test_nf3e_contrato_v2.py::TestEventos::test_onb_052_xml_de_evento_inexistente` | estados de contingência e `encerrado` não existem |
| ONB-060 | parcial | `tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_060_aviso_por_mudanca_de_estado` | faltam os avisos `contingencia.entrou` e `contingencia.saiu` |
| ONB-070 | parcial | `tests/test_bpe_v2.py::TestAmbientes::test_onb_070_onb_074_producao_recusada_ate_a_homologacao_real`<br>`tests/test_contrato_v2_nfse.py::test_onb_070_simulacao_usa_o_duble_mesmo_com_a_sefin_real_configurada`<br>`tests/test_contrato_v2_transportes.py::test_onb_070_cenarios_da_simulacao`<br>`tests/test_contrato_v2_transportes.py::test_onb_070_simulacao_sem_rede_com_marca_e_eventos`<br>`tests/test_dce_v2.py::TestAmbientes::test_onb_070_onb_074_producao_recusada_ate_a_homologacao_real`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_070_producao_recusada`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_070_simulacao_roda_o_caminho_real`<br>`tests/test_nf3e_contrato_v2.py::TestEmissao::test_onb_070_simulacao_sem_resposta_e_reconsulta_nao_consta`<br>`tests/test_nf3e_contrato_v2.py::TestEventos::test_onb_070_cancelamento_em_simulacao`<br>`tests/test_nfcom_v2.py::TestAmbientes::test_onb_070_onb_074_producao_recusada_ate_a_homologacao_real` | produção no `/v2` responde 409 `CAPACIDADE_INDISPONIVEL` |
| ONB-071 | atendido | `tests/test_nf3e_contrato_v2.py::TestLeitura::test_onb_071_outro_tenant_nao_ve` | — |
| ONB-072 | parcial | `tests/test_onb_requisitos_pela_rota.py::test_onb_072_cnpj_base_diferente_do_certificado_e_422_antes_de_transmitir`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_072_filial_do_mesmo_cnpj_base_e_aceita`<br>`tests/test_onb_requisitos_pela_rota.py::test_onb_072_o_cofre_so_devolve_metadados_nunca_o_pfx_nem_a_senha` | o tenant tem um A1 ativo e a emissão o confere pelo CNPJ-base (422 antes de transmitir); escolher entre vários A1 pelo CNPJ-base não existe |
| ONB-073 | parcial | — | o CSC nunca é usado; não há RNTRC no cofre |
| ONB-074 | atendido | `tests/test_bpe_v2.py::TestAmbientes::test_onb_070_onb_074_producao_recusada_ate_a_homologacao_real`<br>`tests/test_contrato_v2_nfse.py::test_onb_074_106_producao_travada`<br>`tests/test_contrato_v2_transportes.py::test_onb_074_106_producao_travada_por_modelo`<br>`tests/test_dce_v2.py::TestAmbientes::test_onb_070_onb_074_producao_recusada_ate_a_homologacao_real`<br>`tests/test_nfcom_v2.py::TestAmbientes::test_onb_070_onb_074_producao_recusada_ate_a_homologacao_real` | — |
| ONB-080 | parcial | — | faltam `LEIAUTE_INDISPONIVEL_NA_DATA`, `CSC_AUSENTE`, `RNTRC_AUSENTE`, `MUNICIPIO_SEM_DRIVER` |
| ONB-090 | parcial | — | não há `?data=` |
| ONB-091 | parcial | — | o pacote declarado é `PL_010h` |
| ONB-100 | parcial | — | goldens do conteúdo pronto; falta remessa |
| ONB-101 | parcial | — | goldens do conteúdo pronto; falta remessa |
| ONB-102 | parcial | — | goldens do conteúdo pronto; falta remessa |
| ONB-103 | parcial | — | goldens do conteúdo pronto; falta remessa |
| ONB-104 | parcial | — | EPEC e SVC pelo `/v2` faltam |
| ONB-105 | falta | — | CNPJ alfanumérico em emitente, destinatário, chave, DV e certificado |
| ONB-106 | externo | — | D2 |
| ONB-110 | parcial | — | — |
| ONB-111 | atendido | `tests/test_onb_requisitos_pela_rota.py::test_onb_111_cancelamento_da_nfce_e_transmitido_110111_com_o_protocolo_do_evento` | NFC-e |
| ONB-112 | falta | — | contingência da NFC-e pelo `/v2` |
| ONB-113 | falta | — | emitente CPF |
| ONB-114 | falta | — | data da NT na Capability API |
| ONB-120 | falta | — | sem motor no `/v2` |
| ONB-121 | falta | — | sem motor no `/v2` |
| ONB-122 | falta | — | sem motor no `/v2` |
| ONB-123 | falta | — | sem motor no `/v2` |
| ONB-124 | falta | — | sem motor no `/v2` |
| ONB-125 | falta | — | sem motor no `/v2` |
| ONB-126 | falta | — | sem motor no `/v2` |
| ONB-130 | falta | — | — |
| ONB-131 | falta | — | — |
| ONB-132 | falta | — | — |
| ONB-133 | falta | — | — |
| ONB-140 | parcial | — | só no `/v1`, com ICMS fixo no gerador do CT-e |
| ONB-141 | parcial | — | só no `/v1` |
| ONB-142 | falta | `tests/test_contrato_v2_transportes.py::test_onb_142_eventos_da_prestacao_do_cte` | comprovante de entrega 110180/181 e multimodal 110160 |
| ONB-143 | parcial | — | só no `/v1` |
| ONB-144 | falta | — | — |
| ONB-150 | parcial | — | só no `/v1` |
| ONB-151 | falta | — | GTV 110170 |
| ONB-160 | falta | — | CT-e Simplificado |
| ONB-170 | parcial | — | só no `/v1` |
| ONB-171 | parcial | `tests/test_contrato_v2_transportes.py::test_onb_171_encerramento_incerto_provado_pela_consulta` | falta o 110116 |
| ONB-172 | parcial | — | só no `/v1` |
| ONB-173 | parcial | — | falta o MDF-e com CT-e Simplificado |
| ONB-174 | parcial | — | só no `/v1` |
| ONB-180 | em_construcao | — | DC-e |
| ONB-181 | em_construcao | — | DC-e |
| ONB-190 | parcial | `tests/test_bpe_v2.py::TestEmissaoComProva::test_onb_190_onb_031_simulacao_autoriza_com_prova_de_15_digitos`<br>`tests/test_dce_v2.py::TestEmissaoComProva::test_onb_190_onb_031_simulacao_autoriza_com_prova_de_16_digitos`<br>`tests/test_nfag_v2.py::TestEmissao::test_onb_190_031_simulacao_autoriza_com_prova_e_xml_pdf`<br>`tests/test_nfcom_v2.py::TestEmissaoComProva::test_onb_190_onb_031_simulacao_autoriza_com_prova_de_16_digitos`<br>`tests/test_nfgas_v2.py::TestEmissao::test_onb_190_031_simulacao_autoriza_com_prova_e_xml_pdf` | NFCom não integrada |
| ONB-191 | parcial | — | eventos do Fisco 2401xx |
| ONB-200 | em_construcao | — | NFAg |
| ONB-201 | em_construcao | — | NFGás |
| ONB-210 | atendido | `tests/test_onb_requisitos_pela_rota.py::test_onb_210_modelos_futuros_aparecem_em_capacidades_e_nenhuma_rota_finge_funcionar` | só o GTV-e segue sem motor; NF3e, NFAg e BP-e já têm |
| ONB-220 | parcial | — | `modelo=nfse-nacional` responde 501 (depende da ONB-223, NFS-e tomada pelo ADN) e o item não traz `prazo_manifestacao` |
| ONB-221 | atendido | `tests/test_onb_recebidos_pela_rota.py::test_onb_221_com_documentos_ainda_por_buscar_nao_ha_espera`<br>`tests/test_onb_recebidos_pela_rota.py::test_onb_221_consumo_indevido_656_barra_os_dois_modos_ate_passar_a_espera`<br>`tests/test_onb_recebidos_pela_rota.py::test_onb_221_sem_documento_a_proxima_consulta_espera_uma_hora_sem_tocar_o_an` | NF-e |
| ONB-222 | parcial | `tests/test_onb_recebidos_pela_rota.py::test_onb_222_nao_realizada_exige_justificativa_de_15_a_255` | o limite de 2 eventos conclusivos é regra do K1 `MANIFESTACAO_PRAZOS`, sem fonte em `sources/`: o motor transmite o terceiro |
| ONB-223 | parcial | — | sem a NFS-e tomada pelo ADN |
| ONB-224 | atendido | `tests/test_onb_recebidos_pela_rota.py::test_onb_224_xml_completo_so_depois_da_ciencia_e_com_o_hash_do_proprio_corpo` | NF-e |

## Não atendidos

- ONB-001 (parcial): `docs/integrations/dz23.md` e `docs/ENTREGA-DZ23.md` continuam escritos à mão, sem gate
- ONB-003 (parcial): `/v2/capacidades` sem `uf`, `municipio` e `data`; NFS-e, CT-e e MDF-e respondem 501
- ONB-014 (falta): é da NFS-e, que não tem motor no `/v2`
- ONB-030 (parcial): `em_contingencia`, `cancelamento_pendente` e `encerrado` nunca são gravados
- ONB-040 (parcial): sem estado `processando` no evento
- ONB-041 (parcial): faltam os eventos dos outros modelos
- ONB-042 (parcial): inutilização no `/v2` sem a data da NT 2023.002
- ONB-043 (falta): contingência só no `/v1`; `contingencia_transmitida: False` fixo no `/v2`
- ONB-050 (parcial): estados de contingência e `encerrado` não existem
- ONB-051 (parcial): estados de contingência e `encerrado` não existem
- ONB-052 (parcial): estados de contingência e `encerrado` não existem
- ONB-060 (parcial): faltam os avisos `contingencia.entrou` e `contingencia.saiu`
- ONB-070 (parcial): produção no `/v2` responde 409 `CAPACIDADE_INDISPONIVEL`
- ONB-072 (parcial): o tenant tem um A1 ativo e a emissão o confere pelo CNPJ-base (422 antes de transmitir); escolher entre vários A1 pelo CNPJ-base não existe
- ONB-073 (parcial): o CSC nunca é usado; não há RNTRC no cofre
- ONB-080 (parcial): faltam `LEIAUTE_INDISPONIVEL_NA_DATA`, `CSC_AUSENTE`, `RNTRC_AUSENTE`, `MUNICIPIO_SEM_DRIVER`
- ONB-090 (parcial): não há `?data=`
- ONB-091 (parcial): o pacote declarado é `PL_010h`
- ONB-100 (parcial): goldens do conteúdo pronto; falta remessa
- ONB-101 (parcial): goldens do conteúdo pronto; falta remessa
- ONB-102 (parcial): goldens do conteúdo pronto; falta remessa
- ONB-103 (parcial): goldens do conteúdo pronto; falta remessa
- ONB-104 (parcial): EPEC e SVC pelo `/v2` faltam
- ONB-105 (falta): CNPJ alfanumérico em emitente, destinatário, chave, DV e certificado
- ONB-106 (externo): D2
- ONB-110 (parcial)
- ONB-112 (falta): contingência da NFC-e pelo `/v2`
- ONB-113 (falta): emitente CPF
- ONB-114 (falta): data da NT na Capability API
- ONB-120 (falta): sem motor no `/v2`
- ONB-121 (falta): sem motor no `/v2`
- ONB-122 (falta): sem motor no `/v2`
- ONB-123 (falta): sem motor no `/v2`
- ONB-124 (falta): sem motor no `/v2`
- ONB-125 (falta): sem motor no `/v2`
- ONB-126 (falta): sem motor no `/v2`
- ONB-130 (falta)
- ONB-131 (falta)
- ONB-132 (falta)
- ONB-133 (falta)
- ONB-140 (parcial): só no `/v1`, com ICMS fixo no gerador do CT-e
- ONB-141 (parcial): só no `/v1`
- ONB-142 (falta): comprovante de entrega 110180/181 e multimodal 110160
- ONB-143 (parcial): só no `/v1`
- ONB-144 (falta)
- ONB-150 (parcial): só no `/v1`
- ONB-151 (falta): GTV 110170
- ONB-160 (falta): CT-e Simplificado
- ONB-170 (parcial): só no `/v1`
- ONB-171 (parcial): falta o 110116
- ONB-172 (parcial): só no `/v1`
- ONB-173 (parcial): falta o MDF-e com CT-e Simplificado
- ONB-174 (parcial): só no `/v1`
- ONB-180 (em_construcao): DC-e
- ONB-181 (em_construcao): DC-e
- ONB-190 (parcial): NFCom não integrada
- ONB-191 (parcial): eventos do Fisco 2401xx
- ONB-200 (em_construcao): NFAg
- ONB-201 (em_construcao): NFGás
- ONB-220 (parcial): `modelo=nfse-nacional` responde 501 (depende da ONB-223, NFS-e tomada pelo ADN) e o item não traz `prazo_manifestacao`
- ONB-222 (parcial): o limite de 2 eventos conclusivos é regra do K1 `MANIFESTACAO_PRAZOS`, sem fonte em `sources/`: o motor transmite o terceiro
- ONB-223 (parcial): sem a NFS-e tomada pelo ADN
