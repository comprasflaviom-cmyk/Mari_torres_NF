"""Leitura e validação da planilha `faturamento.xlsx`."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

COLUNAS_OBRIGATORIAS = [
    "CNPJ_Cliente",
    "Razao_Social",
    "Email_Cliente",
    "Valor_Servico",
    "Descricao_Servico",
]

# Colunas opcionais que, se existirem, enriquecem a DPS do tomador.
COLUNAS_OPCIONAIS = [
    "Logradouro",
    "Numero",
    "Complemento",
    "Bairro",
    "Cod_Municipio",   # IBGE, 7 dígitos
    "UF",
    "CEP",
    "Telefone",
]

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ErroPlanilha(ValueError):
    """Problema estrutural na planilha (coluna faltando, arquivo ausente)."""


@dataclass
class LinhaFaturamento:
    """Uma linha da planilha, já normalizada e validada."""

    numero_linha: int          # linha como aparece no Excel (cabeçalho = 1)
    documento_tomador: str     # somente dígitos: 14 = CNPJ, 11 = CPF
    razao_social: str
    email: str
    valor_servico: Decimal     # 2 casas decimais
    descricao: str
    extras: dict[str, str]     # colunas opcionais preenchidas

    # Desligado quando o cliente está marcado no cadastro para não receber a
    # NFS-e por e-mail. A nota é emitida e arquivada do mesmo jeito.
    enviar_email: bool = True

    # Códigos de serviço só desta nota (nota manual). None = os da Configuração.
    codigo_tributacao_nacional: str | None = None
    codigo_tributacao_municipal: str | None = None
    # Correção de nota já emitida: {"chave": ..., "motivo": "99", "justificativa": ...}.
    # Vira o grupo <subst> da DPS; autorizada a nova, a Receita cancela a antiga.
    substituicao: dict | None = None

    def codigos_de_servico(self, padrao_nacional: str, padrao_municipal: str) -> tuple[str, str]:
        """(cTribNac, cTribMun) que vão nesta nota."""
        if self.codigo_tributacao_nacional is None:
            return padrao_nacional, padrao_municipal
        return self.codigo_tributacao_nacional, self.codigo_tributacao_municipal or ""

    @property
    def tipo_documento(self) -> str:
        return "CNPJ" if len(self.documento_tomador) == 14 else "CPF"


def somente_digitos(valor: object) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def validar_dv_cnpj(cnpj: str) -> bool:
    if len(cnpj) != 14 or cnpj == cnpj[0] * 14:
        return False
    for tamanho in (12, 13):
        pesos = list(range(tamanho - 7, 1, -1)) + list(range(9, 1, -1))
        soma = sum(int(d) * p for d, p in zip(cnpj[:tamanho], pesos))
        dv = 11 - soma % 11
        dv = 0 if dv >= 10 else dv
        if dv != int(cnpj[tamanho]):
            return False
    return True


def validar_dv_cpf(cpf: str) -> bool:
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    for tamanho in (9, 10):
        soma = sum(int(d) * (tamanho + 1 - i) for i, d in enumerate(cpf[:tamanho]))
        dv = (soma * 10) % 11 % 10
        if dv != int(cpf[tamanho]):
            return False
    return True


def _celula(linha: pd.Series, coluna: str) -> str:
    """Texto da célula; vazio para célula vazia.

    Com dtype=str, o pandas devolve NaN (um float) para célula vazia — e
    `str(nan or "")` vira "nan", porque NaN é verdadeiro. Foi assim que valor
    vazio derrubava a importação inteira e descrição vazia virava "nan".
    """
    valor = linha.get(coluna)
    if valor is None or (isinstance(valor, float) and valor != valor):
        return ""
    return str(valor).strip()


def _converter_valor(bruto: object) -> Decimal:
    """Aceita 1234.56, "1.234,56", "R$ 1.234,56" e devolve Decimal com 2 casas."""
    if bruto in (None, ""):
        raise ValueError("Valor_Servico está vazio.")
    if isinstance(bruto, (int, float, Decimal)):
        valor = Decimal(str(bruto))
    else:
        texto = str(bruto or "").strip().replace("R$", "").replace(" ", "")
        if "," in texto:                       # formato brasileiro
            texto = texto.replace(".", "").replace(",", ".")
        try:
            valor = Decimal(texto)
        except InvalidOperation as exc:
            raise ValueError(f"Valor_Servico inválido: {bruto!r}") from exc
    if not valor.is_finite():
        raise ValueError(f"Valor_Servico inválido: {bruto!r}")
    if valor <= 0:
        raise ValueError(f"Valor_Servico deve ser maior que zero (recebido: {bruto!r}).")
    return valor.quantize(Decimal("0.01"))


def ler_planilha(caminho: Path) -> pd.DataFrame:
    """Lê o .xlsx e garante a presença das colunas obrigatórias."""
    if not caminho.exists():
        raise ErroPlanilha(f"Planilha não encontrada: {caminho}")

    # dtype=str preserva CNPJs com zeros à esquerda; Valor_Servico é convertido depois.
    try:
        df = pd.read_excel(caminho, engine="openpyxl", dtype=str)
    except Exception as exc:  # noqa: BLE001 — .xls, .csv, arquivo corrompido: tudo vira a mesma orientação
        raise ErroPlanilha(
            f"Não foi possível ler {caminho.name} como planilha do Excel (.xlsx). "
            "Se ela foi salva como .xls, .csv ou em outro formato, abra no Excel e use "
            "Arquivo → Salvar como → \"Pasta de Trabalho do Excel (*.xlsx)\"."
        ) from exc
    df.columns = [str(c).strip() for c in df.columns]

    faltantes = [c for c in COLUNAS_OBRIGATORIAS if c not in df.columns]
    if faltantes:
        raise ErroPlanilha(
            "Colunas obrigatórias ausentes em "
            f"{caminho.name}: {', '.join(faltantes)}. "
            f"Esperado: {', '.join(COLUNAS_OBRIGATORIAS)}."
        )
    return df


def validar_linha(indice: int, linha: pd.Series) -> LinhaFaturamento:
    """Valida uma linha. Levanta ValueError com a causa exata em caso de erro."""
    # +2: pandas indexa a partir de 0 e a linha 1 do Excel é o cabeçalho.
    numero_linha = indice + 2

    documento = somente_digitos(_celula(linha, "CNPJ_Cliente"))
    if len(documento) == 14:
        if not validar_dv_cnpj(documento):
            raise ValueError(f"CNPJ_Cliente com dígito verificador inválido: {documento}")
    elif len(documento) == 11:
        if not validar_dv_cpf(documento):
            raise ValueError(f"CPF do cliente com dígito verificador inválido: {documento}")
    else:
        raise ValueError(
            f"CNPJ_Cliente deve ter 14 dígitos (ou 11, para CPF). Recebido: {documento or 'vazio'!r}"
        )

    razao = _celula(linha, "Razao_Social")
    if not razao:
        raise ValueError("Razao_Social está vazia.")

    email = _celula(linha, "Email_Cliente")
    if email and not _EMAIL.match(email):
        raise ValueError(f"Email_Cliente inválido: {email!r}")

    descricao = " ".join(_celula(linha, "Descricao_Servico").split())
    if len(descricao) < 1:
        raise ValueError("Descricao_Servico está vazia.")
    if len(descricao) > 2000:   # xDescServ do layout aceita até 2000 caracteres
        raise ValueError(f"Descricao_Servico excede 2000 caracteres ({len(descricao)}).")

    extras = {coluna: _celula(linha, coluna) for coluna in COLUNAS_OPCIONAIS if _celula(linha, coluna)}

    return LinhaFaturamento(
        numero_linha=numero_linha,
        documento_tomador=documento,
        razao_social=razao[:300],
        email=email,
        valor_servico=_converter_valor(_celula(linha, "Valor_Servico")),
        descricao=descricao,
        extras=extras,
    )


def iterar_faturamento(caminho: Path):
    """Gera `(indice, LinhaFaturamento | None, erro | None)` para cada linha útil."""
    df = ler_planilha(caminho)
    for indice, linha in df.iterrows():
        # Ignora linhas totalmente em branco deixadas pelo Excel.
        if linha.isna().all():
            continue
        try:
            yield indice, validar_linha(indice, linha), None
        except ValueError as exc:
            yield indice, None, str(exc)
        except Exception as exc:  # noqa: BLE001 — uma linha estranha não derruba a planilha inteira
            yield indice, None, f"Linha ilegível ({type(exc).__name__}: {exc})."
