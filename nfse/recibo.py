"""
Recibo de prestação de serviço (PDF), sem passar pela Receita.

Não é nota fiscal e não se parece com uma: não leva chave de acesso, QR code
nem o nome "NFS-e". O layout segue o papel timbrado da empresa (logo no alto,
texto curto, rodapé com contato) e é ajustável em Configuração → Recibo.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from reportlab.lib.colors import HexColor, black
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from .danfse import _municipio_uf

MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]

_UNIDADES = ["", "um", "dois", "três", "quatro", "cinco", "seis", "sete", "oito", "nove",
             "dez", "onze", "doze", "treze", "quatorze", "quinze", "dezesseis", "dezessete",
             "dezoito", "dezenove"]
_DEZENAS = ["", "", "vinte", "trinta", "quarenta", "cinquenta", "sessenta", "setenta",
            "oitenta", "noventa"]
_CENTENAS = ["", "cento", "duzentos", "trezentos", "quatrocentos", "quinhentos", "seiscentos",
             "setecentos", "oitocentos", "novecentos"]
_GRUPOS = [(10**9, "bilhão", "bilhões"), (10**6, "milhão", "milhões"), (10**3, "mil", "mil")]


def _ate_999(n: int) -> str:
    if n == 100:
        return "cem"
    partes = []
    if n >= 100:
        partes.append(_CENTENAS[n // 100])
    resto = n % 100
    if resto >= 20:
        partes.append(_DEZENAS[resto // 10] + (f" e {_UNIDADES[resto % 10]}" if resto % 10 else ""))
    elif resto:
        partes.append(_UNIDADES[resto])
    return " e ".join(partes)


def _inteiro_por_extenso(n: int) -> str:
    if n == 0:
        return "zero"
    blocos: list[tuple[int, str]] = []
    for divisor, singular, plural in _GRUPOS:
        grupo, n = divmod(n, divisor)
        if grupo:
            if divisor == 1000:
                blocos.append((grupo, "mil" if grupo == 1 else f"{_ate_999(grupo)} mil"))
            else:
                blocos.append((grupo, f"{_ate_999(grupo)} {singular if grupo == 1 else plural}"))
    if n:
        blocos.append((n, _ate_999(n)))

    texto = blocos[0][1]
    for valor, palavras in blocos[1:]:
        # "mil e quinhentos", "mil e vinte" — mas "mil quinhentos e vinte".
        texto += (" e " if valor < 100 or valor % 100 == 0 else " ") + palavras
    return texto


def valor_por_extenso(valor: Decimal) -> str:
    """4500.00 → "quatro mil e quinhentos reais"."""
    centavos_total = int((Decimal(valor) * 100).quantize(Decimal("1")))
    reais, centavos = divmod(centavos_total, 100)
    partes = []
    if reais:
        texto = _inteiro_por_extenso(reais)
        if reais % 10**6 == 0:            # "um milhão de reais"
            texto += " de"
        partes.append(texto + (" real" if reais == 1 else " reais"))
    if centavos:
        partes.append(_inteiro_por_extenso(centavos) + (" centavo" if centavos == 1 else " centavos"))
    return " e ".join(partes) or "zero reais"


def moeda(valor: Decimal) -> str:
    return f"{Decimal(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def formatar_documento(documento: str) -> str:
    d = "".join(c for c in documento if c.isdigit())
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    return documento


def data_por_extenso(dia: date) -> str:
    return f"{dia.day} de {MESES[dia.month - 1]} de {dia.year}"


@dataclass
class DadosRecibo:
    numero: int | str      # "1-0001" (série-número) ou só o número
    data: date
    valor: Decimal
    descricao: str
    tomador_nome: str
    tomador_documento: str
    prestador_nome: str
    prestador_documento: str
    prestador_endereco: str = ""
    prestador_cod_municipio: str = ""
    assinante: str = ""

    @property
    def cidade(self) -> str:
        return _municipio_uf(self.prestador_cod_municipio)[0] if self.prestador_cod_municipio else ""


# ---------------------------------------------------------------------------
# Modelo (layout) do recibo — ajustável pela cliente em Configuração → Recibo
# ---------------------------------------------------------------------------
TEXTO_PADRAO = """À {tomador}:
{descricao}
VALOR: R$ {valor}.
DATA: {data}
PIX: {pix}"""

COR_PADRAO = "#668c6a"   # o verde da logo da empresa

# Campos que o texto do recibo aceita — a tela de Configuração lista estes.
CAMPOS_TEXTO = {
    "tomador": "nome do cliente",
    "documento": "CNPJ/CPF do cliente",
    "descricao": "o \"referente a\" digitado na hora",
    "valor": "valor (ex.: 4.500,00)",
    "valor_extenso": "valor por extenso",
    "data": "data (ex.: 10/10/2026)",
    "data_extenso": "data por extenso (ex.: 10 de outubro de 2026)",
    "cidade": "cidade da empresa",
    "numero": "número do recibo (ex.: 1-0001)",
    "pix": "chave PIX",
    "empresa": "nome da empresa",
    "cnpj_empresa": "CNPJ da empresa",
    "endereco_empresa": "endereço da empresa",
    "assinante": "quem assina",
}

# (arquivo no Windows, fonte embutida do PDF se ele não existir)
FONTES = {
    "arial": (("arial.ttf", "arialbd.ttf"), ("Helvetica", "Helvetica-Bold")),
    "comic": (("comic.ttf", "comicbd.ttf"), ("Helvetica", "Helvetica-Bold")),
    "times": (("times.ttf", "timesbd.ttf"), ("Times-Roman", "Times-Bold")),
}


@dataclass
class ModeloRecibo:
    texto: str = TEXTO_PADRAO
    maiusculas: bool = True
    fonte: str = "arial"
    tamanho: float = 11
    cor: str = COR_PADRAO
    logo: Path | None = None
    rodape_imagem: Path | None = None
    rodape_texto: str = ""
    pix: str = ""
    mostrar_numero: bool = False
    aviso_nao_fiscal: bool = False


def _fonte(nome: str) -> tuple[str, str]:
    """(normal, negrito) já registradas no reportlab."""
    arquivos, embutidas = FONTES.get(nome, FONTES["arial"])
    pasta = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    registradas = []
    for arquivo, reserva in zip(arquivos, embutidas):
        apelido = f"Recibo-{arquivo}"
        caminho = pasta / arquivo
        try:
            if apelido not in pdfmetrics.getRegisteredFontNames():
                if not caminho.exists():
                    raise FileNotFoundError(caminho)
                pdfmetrics.registerFont(TTFont(apelido, str(caminho)))
            registradas.append(apelido)
        except Exception:  # noqa: BLE001 — sem a fonte do Windows, usa a equivalente do PDF
            registradas.append(reserva)
    return registradas[0], registradas[1]


class _Campos(dict):
    """Campo desconhecido no texto fica como está, em vez de quebrar o recibo."""

    def __missing__(self, chave):
        return "{" + chave + "}"


def campos_do_recibo(d: DadosRecibo, pix: str = "") -> dict[str, str]:
    return {
        "tomador": d.tomador_nome,
        "documento": formatar_documento(d.tomador_documento),
        "descricao": d.descricao.strip().rstrip("."),
        "valor": moeda(d.valor),
        "valor_extenso": valor_por_extenso(d.valor),
        "data": d.data.strftime("%d/%m/%Y"),
        "data_extenso": data_por_extenso(d.data),
        "cidade": d.cidade,
        "numero": d.numero if isinstance(d.numero, str) else f"{d.numero:04d}",
        "pix": pix.strip(),
        "empresa": d.prestador_nome,
        "cnpj_empresa": formatar_documento(d.prestador_documento),
        "endereco_empresa": d.prestador_endereco,
        "assinante": d.assinante or d.prestador_nome,
    }


def preencher_texto(texto: str, campos: dict[str, str]) -> list[str]:
    """Troca os {campos}. Linha com campo vazio some (ex.: "PIX:" sem chave)."""
    linhas = []
    for linha in texto.replace("\r\n", "\n").split("\n"):
        usados = re.findall(r"{(\w+)}", linha)
        if any(u in campos and not str(campos[u]).strip() for u in usados):
            continue
        linhas.append(linha.format_map(_Campos(campos)) if usados else linha)
    return linhas


def _imagem(c: Canvas, caminho: Path | None, x: float, y_topo: float, largura_max: float,
            altura_max: float, centro: bool = False) -> float:
    """Desenha a imagem cabendo na caixa; devolve a altura usada (0 se não houver)."""
    if not caminho or not Path(caminho).is_file():
        return 0
    try:
        imagem = ImageReader(str(caminho))
        largura, altura = imagem.getSize()
    except Exception:  # noqa: BLE001 — imagem inválida não impede o recibo
        return 0
    escala = min(largura_max / largura, altura_max / altura)
    w, h = largura * escala, altura * escala
    if centro:
        x -= w / 2
    c.drawImage(imagem, x, y_topo - h, w, h, mask="auto")
    return h


def gerar_recibo(d: DadosRecibo, modelo: ModeloRecibo | None = None) -> bytes:
    """PDF A4: logo no alto, as linhas do texto e o rodapé no pé da página."""
    modelo = modelo or ModeloRecibo()
    normal, negrito = _fonte(modelo.fonte)
    try:
        cor = HexColor(modelo.cor)
    except ValueError:
        cor = HexColor(COR_PADRAO)

    buffer = BytesIO()
    c = Canvas(buffer, pagesize=A4)
    rotulo = d.numero if isinstance(d.numero, str) else f"{d.numero:04d}"
    c.setTitle(f"Recibo {rotulo} - {d.tomador_nome}")
    largura, altura = A4
    margem = 2.0 * cm

    # Logo no canto superior esquerdo (como no papel timbrado da empresa).
    topo = altura - 1.2 * cm
    altura_logo = _imagem(c, modelo.logo, 1.4 * cm, topo, 4.6 * cm, 3.3 * cm)
    if modelo.mostrar_numero:
        c.setFont(normal, 9)
        c.setFillColor(HexColor("#5b666f"))
        c.drawRightString(largura - margem, topo - 0.4 * cm, f"Recibo nº {rotulo}")
        c.setFillColor(black)

    # Corpo: uma linha do texto por parágrafo.
    y = topo - max(altura_logo, 1.5 * cm) - 1.6 * cm
    tamanho = modelo.tamanho
    c.setFont(normal, tamanho)
    largura_texto = largura - 2 * margem
    for linha in preencher_texto(modelo.texto, campos_do_recibo(d, modelo.pix)):
        if modelo.maiusculas:
            linha = linha.upper()
        if not linha.strip():
            y -= tamanho * 0.9          # linha em branco = espaço extra
            continue
        for pedaco in simpleSplit(linha, normal, tamanho, largura_texto) or [""]:
            c.drawString(margem, y, pedaco)
            y -= tamanho * 1.45
        y -= tamanho * 0.75

    # Rodapé: imagem (como no modelo da empresa) ou texto na cor da marca.
    base = 1.9 * cm
    meio = largura / 2
    if modelo.rodape_imagem and Path(modelo.rodape_imagem).is_file():
        _imagem(c, modelo.rodape_imagem, meio, base + 1.4 * cm, 9.0 * cm, 1.4 * cm, centro=True)
    elif modelo.rodape_texto.strip():
        c.setFillColor(cor)
        linhas = [l for l in modelo.rodape_texto.replace("\r\n", "\n").split("\n") if l.strip()]
        for i, linha in enumerate(linhas[:3]):
            c.setFont(negrito, 9)
            c.drawCentredString(meio, base + (len(linhas[:3]) - 1 - i) * 0.5 * cm + 0.2 * cm, linha.strip())
        c.setFillColor(black)
    if modelo.aviso_nao_fiscal:
        c.setFont(normal, 7)
        c.setFillColor(HexColor("#5b666f"))
        c.drawCentredString(meio, 1.0 * cm, "Este recibo não é nota fiscal e não tem valor fiscal.")
        c.setFillColor(black)

    c.showPage()
    c.save()
    return buffer.getvalue()
