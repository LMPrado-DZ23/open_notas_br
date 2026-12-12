// Extrator do oráculo oficial do DANFSe (open_notas_br, só teste).
//
// Este arquivo é nosso; o gerador é o da Receita Federal
// (github.com/ReceitaFederal/calculadora-rtc-gerador-danfse, MIT). O script
// `scripts/oraculo_danfse_oficial.py` copia este `main.go` para dentro do
// checkout fixado por SHA (os pacotes `internal/` só podem ser importados de
// dentro do próprio módulo) e compila.
//
// Uso: danfse-oraculo <nota.xml> [<saida.pdf>]
//
// Imprime em stdout o `DocumentoDanfse` em JSON — o contrato de apresentação
// que o renderizador oficial desenha no PDF — e, se pedido, grava o PDF oficial.
// Não abre rede, não lê variável de ambiente e não escreve nada além do PDF.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"

	"danfse-service/internal/domain/enums"
	"danfse-service/internal/domain/localidade"
	"danfse-service/internal/renderer"
	"danfse-service/internal/service"
)

func main() {
	if err := executar(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "danfse-oraculo:", err)
		os.Exit(1)
	}
}

func executar(args []string) error {
	if len(args) < 1 || len(args) > 2 {
		return fmt.Errorf("uso: danfse-oraculo <nota.xml> [<saida.pdf>]")
	}
	xml, err := os.ReadFile(args[0])
	if err != nil {
		return err
	}

	ctx := context.Background()
	preparador := service.NovoServicoPreparacaoDanfse(localidade.BuscarMunicipioGerado)
	nota, err := preparador.Executar(ctx, xml, enums.VALIDA)
	if err != nil {
		return err
	}
	documento := service.NovoServicoApresentacaoDanfse().Apresentar(nota)

	if len(args) == 2 {
		renderizador, err := renderer.NewRenderer()
		if err != nil {
			return err
		}
		pdf, err := renderizador.Renderizar(ctx, documento)
		if err != nil {
			return err
		}
		if err := os.WriteFile(args[1], pdf, 0o600); err != nil {
			return err
		}
	}

	saida := json.NewEncoder(os.Stdout)
	saida.SetIndent("", "  ")
	return saida.Encode(documento)
}
