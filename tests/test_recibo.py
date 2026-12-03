"""Recibo de serviço: valor por extenso e PDF."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest

from nfse.recibo import DadosRecibo, ModeloRecibo, gerar_recibo, preencher_texto, valor_por_extenso


@pytest.mark.parametrize("valor, esperado", [
    ("4500", "quatro mil e quinhentos reais"),
    ("1", "um real"),
    ("0.50", "cinquenta centavos"),
    ("1.01", "um real e um centavo"),
    ("100", "cem reais"),
    ("101", "cento e um reais"),
    ("1000", "mil reais"),
    ("1550", "mil quinhentos e cinquenta reais"),
    ("1000000", "um milhão de reais"),
    ("2500000", "dois milhões e quinhentos mil reais"),
    ("123456.78", "cento e vinte e três mil quatrocentos e cinquenta e seis reais "
                  "e setenta e oito centavos"),
])
def test_valor_por_extenso(valor, esperado):
    assert valor_por_extenso(Decimal(valor)) == esperado


def _dados(**extra) -> DadosRecibo:
    return DadosRecibo(
        numero="1-0007", data=date(2026, 10, 10), valor=Decimal("2200.00"),
        descricao="prestação de serviço referente ao mês de setembro",
        tomador_nome="Annaka", tomador_documento="11444777000161",
        prestador_nome="Empresa Teste LTDA", prestador_documento="11222333000181",
        prestador_cod_municipio="3304557", **extra,
    )


def _texto_do_pdf(pdf: bytes) -> str:
    from pypdf import PdfReader

    return " ".join(PdfReader(BytesIO(pdf)).pages[0].extract_text().split())


def test_layout_padrao_segue_o_modelo_da_empresa():
    texto = _texto_do_pdf(gerar_recibo(_dados(), ModeloRecibo(pix="21988006286")))
    assert "À ANNAKA:" in texto
    assert "PRESTAÇÃO DE SERVIÇO REFERENTE AO MÊS DE SETEMBRO" in texto
    assert "VALOR: R$ 2.200,00." in texto
    assert "DATA: 10/10/2026" in texto
    assert "PIX: 21988006286" in texto
    assert "1-0007" not in texto            # número só aparece se pedir
    assert "NFS-e" not in texto


def test_linha_com_campo_vazio_some_e_campo_desconhecido_fica():
    linhas = preencher_texto("PIX: {pix}\nTotal: {valor}\n{campo_inexistente}",
                             {"pix": "", "valor": "1,00"})
    assert linhas == ["Total: 1,00", "{campo_inexistente}"]


def test_texto_personalizado_numero_e_aviso():
    modelo = ModeloRecibo(
        texto="Recebemos de {tomador}, {documento}, {valor_extenso}.\n{cidade}, {data_extenso}.",
        maiusculas=False, mostrar_numero=True, aviso_nao_fiscal=True,
        rodape_texto="contato@empresa.com.br",
    )
    texto = _texto_do_pdf(gerar_recibo(_dados(), modelo))
    assert "Recebemos de Annaka, 11.444.777/0001-61, dois mil e duzentos reais." in texto
    assert "Rio de Janeiro, 10 de outubro de 2026." in texto
    assert "Recibo nº 1-0007" in texto
    assert "não é nota fiscal" in texto
    assert "contato@empresa.com.br" in texto


def test_logo_entra_no_pdf(tmp_path):
    from PIL import Image
    from pypdf import PdfReader

    logo = tmp_path / "logo.png"
    Image.new("RGBA", (200, 120), (102, 140, 106, 255)).save(logo)
    pdf = gerar_recibo(_dados(), ModeloRecibo(logo=logo))
    assert len(PdfReader(BytesIO(pdf)).pages[0].images) == 1
    # Logo apagada da pasta: o recibo sai assim mesmo, só sem imagem.
    logo.unlink()
    assert gerar_recibo(_dados(), ModeloRecibo(logo=logo))[:4] == b"%PDF"
