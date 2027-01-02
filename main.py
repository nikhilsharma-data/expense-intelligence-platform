import hashlib
import hmac
from html import escape
import json
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil, isfinite
import os
import re
import secrets
import unicodedata
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from typing import Annotated, List, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import bcrypt
import jwt
import pdfplumber
from pypdf import PdfReader
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from psycopg2.extras import execute_values

import resend

from db import get_db_connection
from analytics import (
    detect_unusual_spending,
    monthly_spending_forecast,
    summarize_statement_coverage,
)
from transaction_explanations import build_transaction_categorization_explanation
from statement_parser import (
    StatementParseError,
    StatementParseResult,
    currency_hint,
    extract_statement_period,
    parse_indian_amount,
    parse_indian_date,
    parse_statement_file,
)

# -------------------------------
# Configuration
# -------------------------------
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "ALLOWED_ORIGINS",
        "http://localhost:8501,http://127.0.0.1:8501",
    ).split(",")
    if origin.strip()
]

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

MAX_UPLOAD_SIZE_BYTES = (
    int(os.getenv("MAX_UPLOAD_SIZE_MB", "10")) * 1024 * 1024
)
MAX_UPLOAD_ROWS = int(os.getenv("MAX_UPLOAD_ROWS", "5000"))
MAX_PDF_PAGES = 100

JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXPIRATION_MINUTES = int(
    os.getenv("JWT_EXPIRATION_MINUTES", "60")
)
RESEND_API_KEY = os.getenv("RESEND_API_KEY")
RESEND_FROM_EMAIL = os.getenv("RESEND_FROM_EMAIL")
PASSWORD_RESET_URL = os.getenv("PASSWORD_RESET_URL")

if not JWT_SECRET_KEY:
    raise RuntimeError("JWT_SECRET_KEY environment variable is required")

# Rate-limiting configuration (durable PostgreSQL storage, HMAC-SHA256 bucket keys).
# Keep IP-based login bucketing off unless a verified trusted-proxy boundary is configured;
# otherwise all clients behind Render's proxy share a single login_ip lockout bucket.
ENABLE_IP_RATE_LIMIT = os.getenv("ENABLE_IP_RATE_LIMIT", "false").strip().lower() == "true"
RATE_LIMIT_WINDOW_SECONDS = 15 * 60
RATE_LIMIT_LOGIN_IP_EMAIL_MAX_FAILURES = 10
RATE_LIMIT_LOGIN_IP_MAX_FAILURES = 30
RATE_LIMIT_DELETE_ACCOUNT_MAX_FAILURES = 10
RATE_LIMIT_CLEANUP_BATCH_SIZE = 100
RATE_LIMIT_RETENTION_SECONDS = 24 * 60 * 60
_RATE_LIMIT_HMAC_KEY = hmac.new(
    JWT_SECRET_KEY.encode("utf-8"),
    b"expense-intelligence:rate-limit-key:v1",
    hashlib.sha256,
).digest()
_DUMMY_PASSWORD_HASH = bcrypt.hashpw(
    secrets.token_bytes(32),
    bcrypt.gensalt(),
).decode("utf-8")

bearer_scheme = HTTPBearer(auto_error=False)

logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("expense_api")

# -------------------------------
# App & Middleware
# -------------------------------
app = FastAPI(title="Expense Intelligence API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# -------------------------------
# Pydantic Models
# -------------------------------
class SignupRequest(BaseModel):
    model_config = {"extra": "forbid"}

    name: str
    email: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str
    
class DeleteAccountRequest(BaseModel):
    model_config = {"extra": "forbid"}

    password: str = Field(..., min_length=1)


class ForgotPasswordRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class StatusMessage(BaseModel):
    message: str


class SignupResponse(BaseModel):
    status: str
    user_id: int


class LoginResponse(BaseModel):
    status: str
    user_id: int
    name: str
    access_token: str


class OverviewTransactionOut(BaseModel):
    date: str
    description: str
    amount: float
    category: str


class TransactionOut(OverviewTransactionOut):
    id: Optional[int] = None
    needs_categorization: bool = False
    categorization_explanation: Optional[dict] = None


class CategoryUpdateRequest(BaseModel):
    category: str
    remember_merchant: bool = False
    apply_to_matching: bool = False


class MerchantRuleUpdateRequest(BaseModel):
    category: str


class MerchantRuleOut(BaseModel):
    id: int
    merchant: str
    normalized_merchant: str
    category: str


class CategoryOut(BaseModel):
    category: str
    total: float


class TrendOut(BaseModel):
    month: str
    total: float


class SummaryOut(BaseModel):
    total: float
    total_expense: float
    total_income: float
    savings_percent: float


class UploadResponse(BaseModel):
    status: str
    rows_loaded: Optional[int] = None
    rows_skipped: Optional[int] = None
    rows_detected: Optional[int] = None
    rows_valid: Optional[int] = None
    rows_invalid: Optional[int] = None
    rows_corrected: Optional[int] = None
    rows_excluded: Optional[int] = None
    rows_accepted: Optional[int] = None
    total_income: Optional[float] = None
    total_expenses: Optional[float] = None
    existing_transactions: Optional[int] = None
    account_currency: Optional[str] = None
    currency_persisted: Optional[bool] = None
    source_currency_hint: Optional[str] = None
    currency_confirmation_required: Optional[bool] = None
    invalid_rows: Optional[List[dict]] = None
    duplicate_candidates: Optional[List[dict]] = None
    statement_period_start: Optional[str] = None
    statement_period_end: Optional[str] = None
    statement_period_source: Optional[str] = None
    coverage_recorded: Optional[bool] = None
    preview: Optional[str] = None
    transactions: Optional[List[dict]] = None


class StatementCoverageCreateRequest(BaseModel):
    period_start: date
    period_end: date
    confirm_zero_transactions: bool = False


class InsightResponse(BaseModel):
    insights: List[str]


class DashboardTrendOut(BaseModel):
    month: str
    total: float
    income: float
    expenses: float
    coverage_status: Optional[str] = None


class DashboardOverviewOut(BaseModel):
    summary: SummaryOut
    categories: List[CategoryOut]
    trend: List[DashboardTrendOut]
    insights: InsightResponse
    transactions: List[OverviewTransactionOut]
    transactions_total: int
    available_categories: List[str]
    needs_categorization_count: int = 0
    account_currency: Optional[str] = None
    coverage: dict = Field(default_factory=dict)
    forecast: dict
    anomalies: dict


class MeOut(BaseModel):
    id: int
    name: str
    email: str
    role: str
    is_active: bool


class AdminOverviewOut(BaseModel):
    total_users: int
    active_users: int
    inactive_users: int
    admin_users: int
    total_transactions: int


class AdminUserOut(BaseModel):
    id: int
    name: str
    email: str
    role: str
    is_active: bool


class AdminUsersOut(BaseModel):
    users: List[AdminUserOut]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    user_id: int
    name: str
    email: str
    role: str
    is_active: bool


# -------------------------------
# Database Dependency
# -------------------------------
def _request_connection(request: Request):
    conn = getattr(request.state, "db_connection", None)
    created = conn is None
    if created:
        conn = get_db_connection()
        request.state.db_connection = conn
    return conn, created


def get_db(request: Request):
    conn, _created = _request_connection(request)
    cursor = None
    try:
        cursor = conn.cursor()
        yield conn, cursor
    except Exception:
        conn.rollback()
        raise
    finally:
        try:
            if cursor is not None:
                cursor.close()
        finally:
            try:
                conn.close()
            finally:
                request.state.db_connection = None


# -------------------------------
# Database schema readiness
# -------------------------------
def validate_transaction_ownership_schema(conn):
    """Fail startup unless the active schema enforces transaction ownership.

    The versioned migration is deliberately separate from application startup.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT is_nullable, data_type
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'transactions'
              AND column_name = 'user_id'
            """
        )
        ownership_column = cur.fetchone()
        if ownership_column is None:
            raise RuntimeError(
                "Database schema is missing transactions.user_id. Create the base "
                "tables and apply the transaction-ownership migration before startup."
            )
        nullable, data_type = ownership_column
        if nullable != "NO" or data_type != "integer":
            raise RuntimeError(
                "Database schema requires transactions.user_id to be a non-null "
                "INTEGER. Apply the transaction-ownership migration before startup."
            )

        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM pg_constraint AS ownership_fk
                JOIN pg_class AS transaction_table
                  ON transaction_table.oid = ownership_fk.conrelid
                JOIN pg_namespace AS transaction_schema
                  ON transaction_schema.oid = transaction_table.relnamespace
                JOIN pg_class AS user_table
                  ON user_table.oid = ownership_fk.confrelid
                JOIN pg_namespace AS user_schema
                  ON user_schema.oid = user_table.relnamespace
                JOIN pg_attribute AS transaction_user_id
                  ON transaction_user_id.attrelid = transaction_table.oid
                 AND transaction_user_id.attname = 'user_id'
                 AND transaction_user_id.attnum = ANY(ownership_fk.conkey)
                JOIN pg_attribute AS user_id
                  ON user_id.attrelid = user_table.oid
                 AND user_id.attname = 'id'
                 AND user_id.attnum = ANY(ownership_fk.confkey)
                WHERE ownership_fk.contype = 'f'
                  AND ownership_fk.convalidated
                  AND ownership_fk.confdeltype = 'c'
                  AND ownership_fk.conkey = ARRAY[transaction_user_id.attnum]::smallint[]
                  AND ownership_fk.confkey = ARRAY[user_id.attnum]::smallint[]
                  AND transaction_schema.nspname = current_schema()
                  AND transaction_table.relname = 'transactions'
                  AND user_schema.nspname = current_schema()
                  AND user_table.relname = 'users'
            )
            """
        )
        ownership_fk_exists = cur.fetchone()

    if not ownership_fk_exists or not ownership_fk_exists[0]:
        raise RuntimeError(
            "Database schema is missing the validated transactions.user_id -> "
            "users.id ON DELETE CASCADE foreign key. Apply the transaction-ownership "
            "migration before startup."
        )


def validate_user_role_schema(conn):
    """Require the explicit user-role migration before serving requests."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT column_name, is_nullable, data_type, column_default
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'users'
              AND column_name IN ('role', 'is_active', 'token_version')
            """
        )
        columns = {row[0]: row[1:] for row in cur.fetchall()}
        role = columns.get("role")
        active = columns.get("is_active")
        token_version = columns.get("token_version")
        role_default = re.sub(r"\s+|::text|[()']", "", str(role[2]).lower()) if role else ""
        active_default = re.sub(r"\s+|::boolean|[()]", "", str(active[2]).lower()) if active else ""
        if role is None or role[0] != "NO" or role[1] != "text" or role_default != "user":
            raise RuntimeError(
                "Database schema requires users.role as non-null TEXT with a user default. "
                "Apply the user-role migration before startup."
            )
        if active is None or active[0] != "NO" or active[1] != "boolean" or active_default != "true":
            raise RuntimeError(
                "Database schema requires users.is_active as non-null BOOLEAN with a true default. "
                "Apply the user-role migration before startup."
            )
        if token_version is None or token_version[0] != "NO" or token_version[1] != "integer":
            raise RuntimeError(
                "Database schema requires users.token_version as non-null INTEGER. "
                "Apply the user-role migration before startup."
            )

        cur.execute("SELECT count(*) FROM users WHERE role NOT IN ('user', 'admin') OR role IS NULL OR is_active IS NULL")
        invalid_data = cur.fetchone()
        if not invalid_data or invalid_data[0]:
            raise RuntimeError("Database contains invalid user roles or activation states; repair them before startup.")

        cur.execute(
            """
            SELECT pg_get_constraintdef(role_constraint.oid), role_constraint.convalidated
            FROM pg_constraint AS role_constraint
            JOIN pg_class AS user_table ON user_table.oid = role_constraint.conrelid
            JOIN pg_namespace AS user_schema ON user_schema.oid = user_table.relnamespace
            WHERE role_constraint.contype = 'c'
              AND user_schema.nspname = current_schema()
              AND user_table.relname = 'users'
              AND pg_get_constraintdef(role_constraint.oid) ILIKE '%role%'
            """
        )
        role_constraints = cur.fetchall()

    def equivalent_role_check(definition):
        compact = re.sub(r"\s+|::text|\"", "", str(definition).lower())
        return compact in {
            "check((role=any(array['user','admin'])))",
            "check((role=any(array['admin','user'])))",
        }

    if not role_constraints or not any(equivalent_role_check(row[0]) and row[1] for row in role_constraints):
        raise RuntimeError(
            "Database schema is missing a validated users.role check limited to user/admin. "
            "Apply the user-role migration before startup."
        )
    if any(not equivalent_role_check(row[0]) for row in role_constraints):
        raise RuntimeError("Database schema has a conflicting users.role constraint.")


def validate_account_currency_schema(conn):
    """Require nullable legacy currency and an INR default for new accounts."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'users'
              AND column_name = 'account_currency'
            """
        )
        currency_column = cur.fetchone()
        default = (
            re.sub(r"\s+|::text|[()']", "", str(currency_column[2]).lower())
            if currency_column and currency_column[2] is not None
            else ""
        )
        if (
            currency_column is None
            or currency_column[0] != "text"
            or currency_column[1] != "YES"
            or default != "inr"
        ):
            raise RuntimeError(
                "Database schema requires users.account_currency as nullable TEXT "
                "with an INR default for new accounts. Apply migration 003 before startup."
            )

        cur.execute(
            """
            SELECT pg_get_constraintdef(currency_constraint.oid),
                   currency_constraint.convalidated
            FROM pg_constraint AS currency_constraint
            JOIN pg_class AS user_table
              ON user_table.oid = currency_constraint.conrelid
            JOIN pg_namespace AS user_schema
              ON user_schema.oid = user_table.relnamespace
            WHERE currency_constraint.contype = 'c'
              AND user_schema.nspname = current_schema()
              AND user_table.relname = 'users'
              AND pg_get_constraintdef(currency_constraint.oid) ILIKE %s
            """,
            ("%account_currency%",),
        )
        currency_constraints = cur.fetchall()

    def equivalent_currency_check(definition):
        compact = re.sub(r"\s+|::text|[()\"]", "", str(definition).lower())
        return compact in {
            "checkaccount_currencyisnulloraccount_currency='inr'",
            "checkaccount_currency='inr'oraccount_currencyisnull",
        }

    if any(not equivalent_currency_check(row[0]) for row in currency_constraints):
        raise RuntimeError("Database schema has a conflicting users.account_currency constraint.")
    if not currency_constraints or not any(
        equivalent_currency_check(row[0]) and row[1] for row in currency_constraints
    ):
        raise RuntimeError(
            "Database schema is missing a validated nullable-INR users.account_currency "
            "constraint. Apply migration 003 before startup."
        )


def validate_merchant_rules_schema(conn):
    """Require migration 004 transaction metadata and user_merchant_rules schema."""
    supported_categories = {
        "Income", "Rent", "Food", "Groceries", "Transport", "Fuel",
        "Utilities", "Healthcare", "Insurance", "Investments", "Subscriptions",
        "Shopping", "EMI & Loans", "Credit Card Payment", "Cash Withdrawal",
        "Vehicle", "Transfers", "Bank Charges", "Others",
    }
    supported_sources = {"keyword_rule", "merchant_rule", "manual", "fallback"}

    def balanced_parens(text):
        depth = 0
        for ch in text:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return False
        return depth == 0

    def compact_outside_quotes(text, column_name):
        parts = re.split(r"('[^']*')", text)
        compacted = []
        for index, part in enumerate(parts):
            if index % 2 == 1:
                compacted.append(part)
            else:
                cleaned = re.sub(r"::text\b", "", part, flags=re.IGNORECASE)
                cleaned = re.sub(r"[\s()]", "", cleaned)
                cleaned = cleaned.replace(f'"{column_name}"', column_name)
                compacted.append(cleaned.lower())
        return "".join(compacted)

    def equivalent_check(definition, column_name, allowed_values=None, nullable=False, nonempty=False):
        text = str(definition or "").strip()
        if re.search(r"\s+NOT\s+VALID$", text, flags=re.IGNORECASE):
            return False
        if not balanced_parens(text):
            return False
        if nonempty:
            if re.findall(r"'[^']*'", text) != ["''"]:
                return False
            compact = compact_outside_quotes(text, column_name).replace("!=", "<>")
            return compact in {
                f"checkbtrim{column_name}<>''",
                f"check''<>btrim{column_name}",
            }
        expected_literals = {f"'{value}'" for value in allowed_values}
        literals = re.findall(r"'[^']*'", text)
        if len(literals) != len(expected_literals) or set(literals) != expected_literals:
            return False
        skeleton = re.sub(r"'[^']*'", "'__L__'", compact_outside_quotes(text, column_name))
        joined = ",".join(["'__L__'"] * len(expected_literals))
        or_terms = "or".join([f"{column_name}='__L__'"] * len(expected_literals))
        if nullable:
            return skeleton in {
                f"check{column_name}isnullor{column_name}=anyarray[{joined}]",
                f"check{column_name}=anyarray[{joined}]or{column_name}isnull",
                f"check{column_name}isnullor{column_name}in{joined}",
                f"check{column_name}in{joined}or{column_name}isnull",
                f"check{column_name}isnullor{or_terms}",
            }
        return skeleton in {
            f"check{column_name}=anyarray[{joined}]",
            f"check{column_name}in{joined}",
            f"check{or_terms}",
        }

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'transactions'
              AND column_name IN (
                  'source_transaction_id',
                  'normalized_merchant',
                  'needs_categorization',
                  'categorization_source'
              )
            """
        )
        tx_columns = {row[0]: (row[1], row[2], row[3]) for row in cur.fetchall()}
        expected_tx = {
            "source_transaction_id": ("text", "YES"),
            "normalized_merchant": ("text", "YES"),
            "needs_categorization": ("boolean", "NO"),
            "categorization_source": ("text", "YES"),
        }
        if any(
            name not in tx_columns or tx_columns[name][:2] != spec
            for name, spec in expected_tx.items()
        ):
            raise RuntimeError(
                "Database schema is missing compatible transactions categorization metadata "
                "columns. Apply migration 004 before startup."
            )
        needs_default = str(tx_columns["needs_categorization"][2] or "").strip().lower()
        if needs_default not in {"false", "false::boolean"}:
            raise RuntimeError(
                "Database schema requires transactions.needs_categorization to default to FALSE. "
                "Apply migration 004 before startup."
            )

        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = current_schema()
              AND table_name = 'user_merchant_rules'
              AND table_type = 'BASE TABLE'
            """
        )
        if not cur.fetchone():
            raise RuntimeError(
                "Database schema is missing user_merchant_rules table. "
                "Apply migration 004 before startup."
            )

        cur.execute(
            """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'user_merchant_rules'
            """
        )
        rule_columns = {row[0]: (row[1], row[2]) for row in cur.fetchall()}
        expected_rule_columns = {
            "id": ("bigint", "NO"),
            "user_id": ("integer", "NO"),
            "normalized_merchant": ("text", "NO"),
            "display_merchant": ("text", "NO"),
            "category": ("text", "NO"),
            "created_at": ("timestamp with time zone", "NO"),
        }
        if any(
            rule_columns.get(name) != spec
            for name, spec in expected_rule_columns.items()
        ):
            raise RuntimeError(
                "Database schema has an incompatible user_merchant_rules table definition. "
                "Apply migration 004 before startup."
            )

        cur.execute(
            """
            SELECT relation.relname, c.contype, c.confdeltype, c.convalidated,
                   pg_get_constraintdef(c.oid),
                   ARRAY(SELECT attribute.attname
                         FROM unnest(c.conkey) AS key(attnum)
                         JOIN pg_attribute AS attribute
                           ON attribute.attrelid = c.conrelid
                          AND attribute.attnum = key.attnum
                         ORDER BY attribute.attname),
                   ARRAY(SELECT attribute.attname
                         FROM unnest(c.confkey) AS key(attnum)
                         JOIN pg_attribute AS attribute
                           ON attribute.attrelid = c.confrelid
                          AND attribute.attnum = key.attnum
                         ORDER BY attribute.attname),
                   referenced.relname,
                   referenced_namespace.nspname,
                   namespace.nspname
            FROM pg_constraint AS c
            JOIN pg_class AS relation ON relation.oid = c.conrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            LEFT JOIN pg_class AS referenced ON referenced.oid = c.confrelid
            LEFT JOIN pg_namespace AS referenced_namespace ON referenced_namespace.oid = referenced.relnamespace
            WHERE namespace.nspname = current_schema()
              AND relation.relname IN ('transactions', 'user_merchant_rules')
            """
        )
        constraints = cur.fetchall()

    source_checks = [
        row for row in constraints
        if row[0] == "transactions" and row[1] == "c" and "categorization_source" in str(row[4]).lower()
    ]
    if any(
        not equivalent_check(row[4], "categorization_source", supported_sources, nullable=True)
        for row in source_checks
    ) or not any(
        equivalent_check(row[4], "categorization_source", supported_sources, nullable=True) and row[3]
        for row in source_checks
    ):
        raise RuntimeError(
            "Database schema is missing a validated transactions.categorization_source "
            "check constraint. Apply migration 004 before startup."
        )

    rule_rows = [row for row in constraints if row[0] == "user_merchant_rules"]
    if not any(
        row[1] == "u" and row[5] == ["normalized_merchant", "user_id"] and row[3]
        for row in rule_rows
    ):
        raise RuntimeError(
            "Database schema is missing a validated UNIQUE (user_id, normalized_merchant) "
            "constraint on user_merchant_rules. Apply migration 004 before startup."
        )
    if not any(
        row[1] == "f"
        and row[5] == ["user_id"]
        and row[6] == ["id"]
        and row[7] == "users"
        and row[8] == row[9]
        and row[2] == "c"
        and row[3]
        for row in rule_rows
    ):
        raise RuntimeError(
            "Database schema is missing a validated cascading users.id foreign key "
            "on user_merchant_rules. Apply migration 004 before startup."
        )

    for col_name, allowed, is_nonempty, label in (
        ("category", supported_categories, False, "user_merchant_rules.category"),
        ("normalized_merchant", None, True, "user_merchant_rules.normalized_merchant"),
        ("display_merchant", None, True, "user_merchant_rules.display_merchant"),
    ):
        col_checks = [
            row for row in rule_rows
            if row[1] == "c" and col_name in str(row[4]).lower()
        ]
        if any(
            not equivalent_check(row[4], col_name, allowed, nonempty=is_nonempty)
            for row in col_checks
        ) or not any(
            equivalent_check(row[4], col_name, allowed, nonempty=is_nonempty) and row[3]
            for row in col_checks
        ):
            raise RuntimeError(
                f"Database schema is missing a validated {label} check constraint. "
                "Apply migration 004 before startup."
            )


def validate_statement_coverage_schema(conn):
    """Ensure migration 005 has been applied with validated constraints."""
    supported_sources = {"extracted_metadata", "user_confirmed"}

    def balanced_parens(text):
        depth = 0
        for ch in text:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return False
        return depth == 0

    def compact_outside_quotes(text, column_names):
        parts = re.split(r"('[^']*')", text)
        compacted = []
        for index, part in enumerate(parts):
            if index % 2 == 1:
                compacted.append(part)
            else:
                cleaned = re.sub(r"::text\b", "", part, flags=re.IGNORECASE)
                cleaned = re.sub(r"[\s()]", "", cleaned)
                for name in column_names:
                    cleaned = cleaned.replace(f'"{name}"', name)
                compacted.append(cleaned.lower())
        return "".join(compacted)

    def equivalent_order_check(definition):
        text = str(definition or "").strip()
        if re.search(r"\s+NOT\s+VALID$", text, flags=re.IGNORECASE) or not balanced_parens(text):
            return False
        if re.findall(r"'[^']*'", text):
            return False
        return compact_outside_quotes(text, ("period_start", "period_end")) in {
            "checkperiod_end>=period_start",
            "checkperiod_start<=period_end",
        }

    def equivalent_source_check(definition):
        text = str(definition or "").strip()
        if re.search(r"\s+NOT\s+VALID$", text, flags=re.IGNORECASE) or not balanced_parens(text):
            return False
        expected_literals = {f"'{value}'" for value in supported_sources}
        literals = re.findall(r"'[^']*'", text)
        if len(literals) != len(expected_literals) or set(literals) != expected_literals:
            return False
        skeleton = re.sub(r"'[^']*'", "'__L__'", compact_outside_quotes(text, ("source",)))
        joined = ",".join(["'__L__'"] * len(expected_literals))
        or_terms = "or".join(["source='__L__'"] * len(expected_literals))
        return skeleton in {
            f"checksource=anyarray[{joined}]",
            f"checksourcein{joined}",
            f"check{or_terms}",
        }

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = current_schema()
              AND table_name = 'user_statement_coverage'
              AND table_type = 'BASE TABLE'
            """
        )
        if not cur.fetchone():
            raise RuntimeError(
                "Database schema is missing user_statement_coverage table. "
                "Apply migration 005 before startup."
            )

        cur.execute(
            """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'user_statement_coverage'
            """
        )
        coverage_columns = {row[0]: (row[1], row[2]) for row in cur.fetchall()}
        expected_columns = {
            "id": ("bigint", "NO"),
            "user_id": ("integer", "NO"),
            "period_start": ("date", "NO"),
            "period_end": ("date", "NO"),
            "source": ("text", "NO"),
            "created_at": ("timestamp with time zone", "NO"),
        }
        if any(
            coverage_columns.get(name) != spec
            for name, spec in expected_columns.items()
        ):
            raise RuntimeError(
                "Database schema has an incompatible user_statement_coverage table definition. "
                "Apply migration 005 before startup."
            )

        cur.execute(
            """
            SELECT c.contype, c.confdeltype, c.convalidated,
                   pg_get_constraintdef(c.oid),
                   ARRAY(SELECT attribute.attname
                         FROM unnest(c.conkey) AS key(attnum)
                         JOIN pg_attribute AS attribute
                           ON attribute.attrelid = c.conrelid
                          AND attribute.attnum = key.attnum
                         ORDER BY attribute.attname),
                   ARRAY(SELECT attribute.attname
                         FROM unnest(c.confkey) AS key(attnum)
                         JOIN pg_attribute AS attribute
                           ON attribute.attrelid = c.confrelid
                          AND attribute.attnum = key.attnum
                         ORDER BY attribute.attname),
                   referenced.relname,
                   referenced_namespace.nspname,
                   namespace.nspname
            FROM pg_constraint AS c
            JOIN pg_class AS relation ON relation.oid = c.conrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            LEFT JOIN pg_class AS referenced ON referenced.oid = c.confrelid
            LEFT JOIN pg_namespace AS referenced_namespace ON referenced_namespace.oid = referenced.relnamespace
            WHERE namespace.nspname = current_schema()
              AND relation.relname = 'user_statement_coverage'
            """
        )
        constraints = cur.fetchall()

    if not any(
        row[0] == "f"
        and row[4] == ["user_id"]
        and row[5] == ["id"]
        and row[6] == "users"
        and row[7] == row[8]
        and row[1] == "c"
        and row[2]
        for row in constraints
    ):
        raise RuntimeError(
            "Database schema is missing a validated cascading users.id foreign key "
            "on user_statement_coverage. Apply migration 005 before startup."
        )

    order_checks = [
        row for row in constraints
        if row[0] == "c" and "period_end" in str(row[3]).lower()
    ]
    if any(not equivalent_order_check(row[3]) for row in order_checks) or not any(
        equivalent_order_check(row[3]) and row[2] for row in order_checks
    ):
        raise RuntimeError(
            "Database schema is missing a validated user_statement_coverage period order "
            "check constraint. Apply migration 005 before startup."
        )

    source_checks = [
        row for row in constraints
        if row[0] == "c" and "source" in str(row[3]).lower()
    ]
    if any(not equivalent_source_check(row[3]) for row in source_checks) or not any(
        equivalent_source_check(row[3]) and row[2] for row in source_checks
    ):
        raise RuntimeError(
            "Database schema is missing a validated user_statement_coverage.source "
            "check constraint. Apply migration 005 before startup."
        )


def validate_login_rate_limits_schema(conn):
    """Require migration 006 login_rate_limits table, constraints, and cleanup index."""
    supported_bucket_types = {"login_ip_email", "login_ip", "delete_account_user"}

    def balanced_parens(text):
        depth = 0
        for ch in text:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return False
        return depth == 0

    def compact_outside_quotes(text, column_names):
        parts = re.split(r"('[^']*')", str(text or "").strip())
        compacted = []
        for index, part in enumerate(parts):
            if index % 2 == 1:
                compacted.append(part)
            else:
                cleaned = re.sub(r"::text\b", "", part, flags=re.IGNORECASE)
                cleaned = re.sub(r"[\s()]", "", cleaned)
                for name in column_names:
                    cleaned = cleaned.replace(f'"{name}"', name)
                compacted.append(cleaned.lower())
        return "".join(compacted)

    def equivalent_hex_check(definition):
        if not balanced_parens(definition):
            return False
        return (
            re.findall(r"'[^']*'", str(definition)) == ["'^[0-9a-f]{64}$'"]
            and compact_outside_quotes(definition, ("bucket_key",))
            == "checkbucket_key~'^[0-9a-f]{64}$'"
        )

    def equivalent_bucket_type_check(definition):
        if not balanced_parens(definition):
            return False
        expected = {f"'{value}'" for value in supported_bucket_types}
        literals = re.findall(r"'[^']*'", str(definition))
        if len(literals) != len(expected) or set(literals) != expected:
            return False
        skeleton = re.sub(
            r"'[^']*'", "'__L__'", compact_outside_quotes(definition, ("bucket_type",))
        )
        joined = ",".join(["'__L__'"] * len(expected))
        or_terms = "or".join(["bucket_type='__L__'"] * len(expected))
        return skeleton in {
            f"checkbucket_type=anyarray[{joined}]",
            f"checkbucket_typein{joined}",
            f"check{or_terms}",
        }

    def equivalent_failed_count_check(definition):
        if not balanced_parens(definition) or re.findall(r"'[^']*'", str(definition)):
            return False
        return compact_outside_quotes(definition, ("failed_count",)) in {
            "checkfailed_count>=0",
            "check0<=failed_count",
        }

    def equivalent_lock_order_check(definition):
        if not balanced_parens(definition) or re.findall(r"'[^']*'", str(definition)):
            return False
        return compact_outside_quotes(
            definition, ("locked_until", "window_started_at")
        ) in {
            "checklocked_untilisnullorlocked_until>=window_started_at",
            "checklocked_until>=window_started_atorlocked_untilisnull",
            "checklocked_untilisnullorwindow_started_at<=locked_until",
            "checkwindow_started_at<=locked_untilorlocked_untilisnull",
        }

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1
            FROM pg_class AS relation
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = current_schema()
              AND relation.relname = 'login_rate_limits'
              AND relation.relkind = 'r'
            """
        )
        if cur.fetchone() is None:
            raise RuntimeError(
                "Database schema is missing login_rate_limits. Apply migration 006 before startup."
            )

        expected_columns = {
            "bucket_key": ("text", "NO"),
            "bucket_type": ("text", "NO"),
            "failed_count": ("integer", "NO"),
            "window_started_at": ("timestamp with time zone", "NO"),
            "locked_until": ("timestamp with time zone", "YES"),
            "updated_at": ("timestamp with time zone", "NO"),
        }
        cur.execute(
            """
            SELECT column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'login_rate_limits'
            """
        )
        columns = {row[0]: (row[1], row[2], row[3]) for row in cur.fetchall()}
        for col_name, spec in expected_columns.items():
            if col_name not in columns or columns[col_name][:2] != spec:
                raise RuntimeError(
                    f"Database schema has an incompatible login_rate_limits.{col_name} column. "
                    "Apply migration 006 before startup."
                )
        updated_default = re.sub(r"\s+", "", str(columns["updated_at"][2] or "").lower())
        if updated_default not in {"now()", "current_timestamp"}:
            raise RuntimeError(
                "Database schema requires login_rate_limits.updated_at to default to NOW(). "
                "Apply migration 006 before startup."
            )

        cur.execute(
            """
            SELECT array_agg(attribute.attname::text ORDER BY key.ordinality)
            FROM pg_constraint AS c
            JOIN pg_class AS relation ON relation.oid = c.conrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS key(attnum, ordinality) ON TRUE
            JOIN pg_attribute AS attribute
              ON attribute.attrelid = relation.oid
             AND attribute.attnum = key.attnum
            WHERE c.contype = 'p'
              AND namespace.nspname = current_schema()
              AND relation.relname = 'login_rate_limits'
            GROUP BY c.oid
            """
        )
        pk_row = cur.fetchone()
        if not pk_row or pk_row[0] != ["bucket_key"]:
            raise RuntimeError(
                "Database schema requires PRIMARY KEY (bucket_key) on login_rate_limits. "
                "Apply migration 006 before startup."
            )

        cur.execute(
            """
            SELECT pg_get_constraintdef(c.oid), c.convalidated
            FROM pg_constraint AS c
            JOIN pg_class AS relation ON relation.oid = c.conrelid
            JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE c.contype = 'c'
              AND namespace.nspname = current_schema()
              AND relation.relname = 'login_rate_limits'
            """
        )
        checks = cur.fetchall()
        required_checks = (
            ("bucket_key", equivalent_hex_check, "bucket_key format"),
            ("bucket_type", equivalent_bucket_type_check, "bucket_type"),
            ("failed_count", equivalent_failed_count_check, "failed_count"),
            ("locked_until", equivalent_lock_order_check, "locked_until order"),
        )
        for marker, eq_fn, label in required_checks:
            matching = [row for row in checks if marker in str(row[0]).lower()]
            if any(not eq_fn(row[0]) for row in matching):
                raise RuntimeError(
                    f"Database schema has a conflicting login_rate_limits {label} constraint."
                )
            if not matching or not any(eq_fn(row[0]) and row[1] for row in matching):
                raise RuntimeError(
                    f"Database schema is missing a validated login_rate_limits {label} constraint. "
                    "Apply migration 006 before startup."
                )

        cur.execute(
            """
            SELECT idx.indisvalid,
                   am.amname,
                   array_agg(att.attname::text ORDER BY key.ordinality)
            FROM pg_index AS idx
            JOIN pg_class AS tbl ON tbl.oid = idx.indrelid
            JOIN pg_namespace AS ns ON ns.oid = tbl.relnamespace
            JOIN pg_class AS icls ON icls.oid = idx.indexrelid
            JOIN pg_am AS am ON am.oid = icls.relam
            JOIN LATERAL unnest(idx.indkey) WITH ORDINALITY AS key(attnum, ordinality) ON TRUE
            JOIN pg_attribute AS att
              ON att.attrelid = tbl.oid
             AND att.attnum = key.attnum
            WHERE ns.nspname = current_schema()
              AND tbl.relname = 'login_rate_limits'
            GROUP BY idx.indexrelid, idx.indisvalid, am.amname
            """
        )
        indexes = cur.fetchall()
        if not any(
            is_valid and amname == "btree" and cols == ["updated_at", "locked_until"]
            for is_valid, amname, cols in indexes
        ):
            raise RuntimeError(
                "Database schema is missing the validated login_rate_limits cleanup index "
                "on (updated_at, locked_until). Apply migration 006 before startup."
            )


# -------------------------------
# Startup Event
# -------------------------------
@app.on_event("startup")
def startup_db():
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user' CONSTRAINT users_role_allowed_check CHECK (role IN ('user', 'admin')),
                    is_active BOOLEAN NOT NULL DEFAULT TRUE
                );
                """
            )

            cur.execute(
                """
                ALTER TABLE users
                ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS password_reset_tokens (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    token_hash TEXT NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL,
                    used_at TIMESTAMPTZ NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_password_reset_tokens_token_hash
                ON password_reset_tokens(token_hash);
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    date DATE,
                    description TEXT,
                    category TEXT,
                    amount NUMERIC
                );
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_transactions_user_id
                ON transactions(user_id);
                """
            )

        # Persist base tables before checking separately managed migrations. A
        # readiness failure must not roll back the base schema just created.
        conn.commit()
        validate_transaction_ownership_schema(conn)
        validate_user_role_schema(conn)
        validate_account_currency_schema(conn)
        validate_merchant_rules_schema(conn)
        validate_statement_coverage_schema(conn)
        validate_login_rate_limits_schema(conn)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    logger.info("Database tables and transaction ownership constraints verified.")
# -------------------------------
# Helpers
# -------------------------------
def safe_number(val):
    return float(val) if val is not None else 0.0


def bulk_insert_transactions(cur, transactions):
    if not transactions:
        return
    execute_values(
        cur,
        """
        INSERT INTO transactions (
            user_id, date, description, amount, category,
            source_transaction_id, normalized_merchant,
            needs_categorization, categorization_source
        )
        VALUES %s
        """,
        transactions,
        page_size=1000,
    )


SUPPORTED_CATEGORIES = (
    "Income", "Rent", "Food", "Groceries", "Transport", "Fuel",
    "Utilities", "Healthcare", "Insurance", "Investments", "Subscriptions",
    "Shopping", "EMI & Loans", "Credit Card Payment", "Cash Withdrawal",
    "Vehicle", "Transfers", "Bank Charges", "Others",
)

_PAYMENT_PREFIX_TOKENS = {
    "upi", "imps", "neft", "rtgs", "pos", "purchase", "payment", "payments",
    "transfer", "transfers", "bil", "ecs", "ach", "nach", "mmt", "debit",
    "credit", "dr", "cr", "inr", "to", "from", "at", "by", "via",
    "for", "the", "of",
}
_GENERIC_MERCHANT_TOKENS = _PAYMENT_PREFIX_TOKENS | {
    "atm", "cash", "withdrawal", "wdl", "deposit", "dep", "pay", "bank",
    "charge", "charges", "fee", "fees", "penalty", "card", "bill", "billpay",
    "online", "shopping", "txn", "transaction", "ref", "rrn", "utr", "id",
    "order", "ord", "inv", "invoice", "trace", "seq", "stan", "txnid",
    "msg", "no", "store", "shop", "mart", "mall", "retail", "supermarket",
    "hypermarket", "market", "bazaar", "merchant", "vendor", "service",
    "services", "india", "pvt", "ltd", "limited", "llp", "inc", "co",
    "corp", "company", "enterprise", "enterprises", "traders", "branch",
    "outlet", "center", "centre", "point", "hub", "club", "zone", "global",
    "general", "local", "misc", "other", "others", "unknown", "account",
    "wallet", "self", "cashback", "interest", "salary", "rent", "loan",
    "emi", "insurance", "auto", "intl", "domestic", "refund", "reversal",
    "rev", "paytm", "phonepe", "gpay", "googlepay", "bhim", "okaxis",
    "okicici", "okhdfcbank", "oksbi", "ybl", "ibl", "axl", "and", "in", "on",
    "rs",
}
_BUSINESS_ENTITY_SUFFIXES = {
    "enterprise", "enterprises", "traders", "company", "corp",
    "agency", "agencies", "associates", "brothers", "bros", "sons",
    "exports", "imports", "logistics", "builders", "developers",
    "infotech", "technologies", "solutions", "holdings", "ventures",
    "industries", "pharmaceuticals", "pharma",
}


def _extract_merchant_tokens(description):
    """Extract safe merchant tokens after stripping payment rails, VPAs, and references."""
    raw = str(description or "").strip()
    if not raw:
        return []
    # Drop personal UPI/email handles without consuming slash-separated merchant segments.
    text = re.sub(r"[^\s/|,:;]+@[^\s/|,:;]+", " ", raw)
    # Remove RS/Rs. only when clearly used as a currency/payment marker (before a numeric amount or /-).
    text = re.sub(
        r"\bRS\.?(?:\s*[-/:])?\s*\d[\d,]*(?:\.\d+)?(?![A-Za-z])",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\bRS\.?\s*/-", " ", text, flags=re.IGNORECASE)
    # Remove labeled reference/order/invoice identifiers.
    text = re.sub(
        r"\b(?:REF|RRN|UTR|TXN|TXNID|TRANSACTION|ID|ORDER|ORD|INV|INVOICE|TRACE|SEQ|STAN|MSG)\s*[:#/\s-]*[A-Z0-9-]*\d[A-Z0-9-]*\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"[-/|_:,;]+", " ", text)
    # Strip leading payment-rail prefixes without removing meaningful merchant words.
    words = text.split()
    tokens = []
    for word in words:
        cleaned = word.strip(".'\"()[]{}")
        if not cleaned:
            continue
        low = cleaned.lower()
        # Drop standalone numbers and bank/reference codes with 5+ digits (e.g. IFSC/UTR).
        if cleaned.isdigit() or sum(ch.isdigit() for ch in cleaned) >= 5:
            continue
        # Drop payment-prefix markers and short non-alpha noise.
        if low in _PAYMENT_PREFIX_TOKENS:
            continue
        if len(cleaned) < 2 or not any(ch.isalpha() for ch in cleaned):
            continue
        # Strip trailing/leading lone ampersands while keeping tokens like H&M or M&S.
        cleaned = cleaned.strip("&")
        if not cleaned:
            continue
        tokens.append(cleaned)
    return tokens


def normalize_merchant(description):
    """Return a conservative per-user merchant key, or None if generic or unreliable."""
    tokens = _extract_merchant_tokens(description)
    if not tokens:
        return None
    lower_tokens = [token.lower() for token in tokens]
    # Reject descriptions composed solely of generic/bank/category words (e.g. STORE, SHOP, RS).
    has_distinctive_token = any(
        token not in _GENERIC_MERCHANT_TOKENS and sum(ch.isalpha() for ch in token) >= 3
        for token in lower_tokens
    )
    has_rs_business_name = (
        len(lower_tokens) >= 2
        and lower_tokens[0] == "rs"
        and any(token in _BUSINESS_ENTITY_SUFFIXES for token in lower_tokens[1:])
    )
    if not has_distinctive_token and not has_rs_business_name:
        return None
    merchant = " ".join(lower_tokens).strip()
    return merchant[:120] if len(merchant) >= 3 else None


def safe_display_merchant(description):
    """Return a concise display label stripped of payment references and VPAs."""
    if not normalize_merchant(description):
        return None
    tokens = _extract_merchant_tokens(description)
    display = " ".join(
        token.upper() if len(token) == 2 and token.isupper()
        else (token.title() if token.isupper() or token.islower() else token)
        for token in tokens
    )
    return display[:80] if display else None


def categorize_for_user(description, merchant_rules=None):
    """Apply user merchant rules before unchanged keyword rules and Others fallback."""
    normalized = normalize_merchant(description)
    if normalized and merchant_rules and normalized in merchant_rules:
        return merchant_rules[normalized], False, normalized, "merchant_rule"
    category = categorize(description)
    if category == "Others":
        return "Others", True, normalized, "fallback"
    return category, False, normalized, "keyword_rule"


def validate_required_text(value: str, field_name: str, min_length: int = 1):
    if not value or len(value.strip()) < min_length:
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} must be at least {min_length} character(s)",
        )


def normalize_email(email: str) -> str:
    email = (email or "").strip().lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="A valid email address is required")
    return email


def get_date_filter(range_value: str) -> Optional[date]:
    today = date.today()

    if range_value == "30d":
        return today - timedelta(days=30)

    if range_value == "90d":
        return today - timedelta(days=90)

    if range_value == "ytd":
        return date(today.year, 1, 1)

    return None


def build_date_clause(start_date):
    if start_date:
        return " AND date >= %s", (start_date,)
    return "", ()


PDF_LINE_TRANSACTION_RE = re.compile(
    r"^(\d{2}[-/]\d{2}[-/]\d{4})\s+(.+?)\s+"
    r"([\d,]+(?:\.\d{1,2})?)\((Dr|Cr)\)\s+"
    r"[\d,]+(?:\.\d{1,2})?\((Dr|Cr)\)\s*$",
    re.IGNORECASE,
)


def parse_money(value):
    if value is None:
        return None

    cleaned = (
        str(value)
        .replace(",", "")
        .replace("INR", "")
        .replace("Rs.", "")
        .replace("₹", "")
        .strip()
    )

    if not cleaned:
        return None

    try:
        amount = float(cleaned)
        return amount if isfinite(amount) else None
    except ValueError:
        return None


def add_pdf_transaction(transactions, date_str, description, amount):
    if not date_str or not description or amount is None:
        return

    key = (str(date_str).strip(), str(description).strip(), round(float(amount), 2))
    transactions.append(
        {
            "date": key[0],
            "description": key[1],
            "amount": key[2],
        }
    )


def parse_dr_cr_text_line(line):
    match = PDF_LINE_TRANSACTION_RE.match(" ".join(str(line).split()))
    if not match:
        return None

    date_str, description, amount_text, amount_type, _balance_type = match.groups()
    amount = parse_money(amount_text)
    if amount is None:
        return None

    if amount_type.lower() == "dr":
        amount = -amount

    return date_str, description, amount


def parse_pdf_text_transactions(text):
    transactions = []

    for line in (text or "").splitlines():
        parsed = parse_dr_cr_text_line(line)
        if parsed:
            transactions.append(parsed)

    return transactions


def parse_pdf_table_transactions(table):
    transactions = []

    for row in table[1:]:
        cells = [str(cell).strip() if cell is not None else "" for cell in row]
        cells = [cell for cell in cells if cell]

        if not cells:
            continue

        parsed = parse_dr_cr_text_line(" ".join(cells))
        if parsed:
            transactions.append(parsed)
            continue

        if len(row) < 2:
            continue

        date_str = row[0]
        description = row[1]
        withdrawal = row[4] if len(row) > 4 else None
        deposit = row[5] if len(row) > 5 else None

        deposit_amount = parse_money(deposit)
        withdrawal_amount = parse_money(withdrawal)

        if deposit_amount is not None:
            transactions.append((date_str, description, deposit_amount))
        elif withdrawal_amount is not None:
            transactions.append((date_str, description, -withdrawal_amount))

    return transactions


def _read_pdf_text_pages(pdf_bytes):
    """Return secondary selectable text by page, or None when pypdf cannot read it."""
    try:
        reader = PdfReader(BytesIO(pdf_bytes), strict=False)
        if reader.is_encrypted:
            return None
        if len(reader.pages) > MAX_PDF_PAGES:
            raise HTTPException(
                status_code=413,
                detail=f"PDF exceeds the {MAX_PDF_PAGES}-page limit.",
            )
        pages = [page.extract_text() or "" for page in reader.pages]
        return pages or None
    except HTTPException:
        raise
    except Exception:
        return None


def _date_led_line_count(text):
    date_prefix = re.compile(r"^\s*\d{1,2}[-/]\d{1,2}[-/]\d{2,4}\b")
    return sum(bool(date_prefix.match(line)) for line in (text or "").splitlines())


def _pdf_row_key(row):
    return (
        str(row[0]).strip(),
        " ".join(str(row[1]).split()).casefold(),
        round(float(row[2]), 2),
    )


def _normalized_pdf_rows(candidates):
    transactions = []
    for date_str, description, amount in candidates:
        add_pdf_transaction(transactions, date_str, description, amount)
    return [(row["date"], row["description"], row["amount"]) for row in transactions]


def _pdf_page_error(page_number, explanation):
    return HTTPException(
        status_code=422,
        detail=(
            f"PDF page {page_number} {explanation} Existing transactions were not replaced. "
            "Scanned pages without extractable text are unsupported."
        ),
    )


def extract_pdf_transactions(pdf_bytes):
    """Extract only when every page can be validated as supported text transactions."""
    fallback_pages = _read_pdf_text_pages(pdf_bytes)
    try:
        with pdfplumber.open(BytesIO(pdf_bytes)) as pdf:
            if len(pdf.pages) > MAX_PDF_PAGES:
                raise HTTPException(
                    status_code=413,
                    detail=f"PDF exceeds the {MAX_PDF_PAGES}-page limit.",
                )
            if not pdf.pages:
                raise HTTPException(status_code=422, detail="PDF is empty or has no readable pages.")

            if fallback_pages is not None and len(fallback_pages) != len(pdf.pages):
                raise HTTPException(
                    status_code=422,
                    detail="PDF extractors report different page counts. Existing transactions were not replaced.",
                )

            extracted_text = []
            transactions = []
            for page_number, page in enumerate(pdf.pages, start=1):
                try:
                    text = page.extract_text() or ""
                    tables = page.extract_tables() or []
                except Exception:
                    raise _pdf_page_error(page_number, "could not be read completely.") from None

                text_rows = _normalized_pdf_rows(parse_pdf_text_transactions(text))
                table_rows = _normalized_pdf_rows(
                    [row for table in tables if table for row in parse_pdf_table_transactions(table)]
                )
                primary_rows = text_rows + table_rows
                if _date_led_line_count(text) > len(primary_rows):
                    raise _pdf_page_error(
                        page_number,
                        "contains date-led selectable content outside the supported transaction format.",
                    )
                if not primary_rows:
                    raise _pdf_page_error(
                        page_number,
                        "contains no supported transaction rows or has unsupported selectable content.",
                    )

                if fallback_pages is not None:
                    fallback_text = fallback_pages[page_number - 1] or ""
                    fallback_rows = _normalized_pdf_rows(parse_pdf_text_transactions(fallback_text))
                    if text_rows and Counter(map(_pdf_row_key, text_rows)) != Counter(map(_pdf_row_key, fallback_rows)):
                        raise HTTPException(
                            status_code=422,
                            detail=(
                                f"PDF extractors disagree on transaction rows on page {page_number}. "
                                "Existing transactions were not replaced."
                            ),
                        )
                    if not text_rows and table_rows and fallback_rows:
                        table_counts = Counter(map(_pdf_row_key, table_rows))
                        fallback_counts = Counter(map(_pdf_row_key, fallback_rows))
                        if fallback_counts != table_counts:
                            raise HTTPException(
                                status_code=422,
                                detail=(
                                    f"PDF extractors disagree on transaction rows on page {page_number}. "
                                    "Existing transactions were not replaced."
                                ),
                            )

                extracted_text.append(text)
                transactions.extend(
                    {"date": row[0], "description": row[1], "amount": row[2]}
                    for row in primary_rows
                )

            return "\n".join(text for text in extracted_text if text), transactions
    except HTTPException:
        raise
    except Exception:
        if fallback_pages is None:
            logger.info("Uploaded PDF could not be parsed")
            raise HTTPException(
                status_code=422,
                detail="PDF could not be read. Upload a valid text-based statement or CSV file.",
            ) from None
        if len(fallback_pages) > MAX_PDF_PAGES:
            raise HTTPException(
                status_code=413,
                detail=f"PDF exceeds the {MAX_PDF_PAGES}-page limit.",
            ) from None
        if not fallback_pages:
            raise HTTPException(status_code=422, detail="PDF is empty or has no readable pages.") from None

        transactions = []
        for page_number, text in enumerate(fallback_pages, start=1):
            rows = _normalized_pdf_rows(parse_pdf_text_transactions(text))
            if _date_led_line_count(text) > len(rows):
                raise _pdf_page_error(
                    page_number,
                    "contains date-led selectable content outside the supported transaction format.",
                ) from None
            if not rows:
                raise _pdf_page_error(
                    page_number,
                    "could not be validated by the primary extractor or parsed by the text fallback.",
                ) from None
            transactions.extend(
                {"date": row[0], "description": row[1], "amount": row[2]}
                for row in rows
            )
        return "\n".join(text for text in fallback_pages if text), transactions


def has_keyword(desc: str, keywords: tuple[str, ...]) -> bool:
    return any(keyword in desc for keyword in keywords)


def categorize(description: str, *, explain: bool = False):
    desc = " ".join(str(description or "").upper().split())

    category_rules = [
        (
            "Income",
            (
                "SALARY",
                "NEFT CR",
                "IMPS FROM",
                "CASH DEP",
                "CREDIT INTEREST",
                "INTEREST CAPITALISED",
                "FREELANCE PAYMENT",
                "REFUND",
                "REV-",
                "REVERSAL",
            ),
        ),
        (
            "Rent",
            (
                "RENT",
                "HOUSE RENT",
                "LANDLORD",
            ),
        ),
        (
            "Food",
            (
                "SWIGGY",
                "ZOMATO",
                "FOOD",
                "FOODHUB",
                "RESTAURANT",
                "CAFE",
                "DINING",
                "EATERY",
                "PIZZA",
                "DOMINOS",
                "MCDONALD",
                "KFC",
            ),
        ),
        (
            "Groceries",
            (
                "GROCER",
                "GROCERMART",
                "MILK",
                "BIG BAZAAR",
                "DMART",
                "D MART",
                "SUPERMARKET",
                "HYPERMARKET",
                "RELIANCE FRESH",
                "JIOMART",
            ),
        ),
        (
            "Transport",
            (
                "UBER",
                "OLA",
                "RAPIDO",
                "METRO",
                "RAILWAY",
                "IRCTC",
                "BUS",
                "TAXI",
                "CAB",
                "FASTAG",
                "TOLL",
            ),
        ),
        (
            "Fuel",
            (
                "FUEL",
                "PETROL",
                "DIESEL",
                "FUELSTATION",
                "HPCL",
                "BPCL",
                "IOCL",
                "INDIAN OIL",
                "PETROL PUMP",
            ),
        ),
        (
            "Utilities",
            (
                "ELECTRIC",
                "ELECTRICBOARD",
                "BILLPAY",
                "BILL PAY",
                "WATER",
                "GAS",
                "LPG",
                "BROADBAND",
                "INTERNET",
                "MOBILEOPERATOR",
                "RELIANCEJIO",
                "JIO",
                "AIRTEL",
                "VODAFONE",
                "VI ",
                "POSTPAID",
                "PREPAID",
            ),
        ),
        (
            "Healthcare",
            (
                "PHARMACY",
                "MEDICAL",
                "MEDICINE",
                "HOSPITAL",
                "CLINIC",
                "DOCTOR",
                "LAB",
                "DIAGNOSTIC",
                "HEALTH",
            ),
        ),
        (
            "Insurance",
            (
                "INSURE",
                "INSURANCE",
                "HOMEINSURE",
                "ZENITHINSURE",
            ),
        ),
        (
            "Investments",
            (
                "SIP",
                "MUTUAL FUND",
                "MF ",
                "ZERODHA",
                "GROWW",
                "UPSTOX",
                "INVEST",
                "NPS",
                "PPF",
                "FD ",
                "FIXED DEPOSIT",
            ),
        ),
        (
            "Subscriptions",
            (
                "STREAMING",
                "NETFLIX",
                "SUBSCRIPTION",
                "SPOTIFY",
                "HOTSTAR",
                "PRIME",
                "YOUTUBE",
                "APPLE.COM",
                "GOOGLE PLAY",
            ),
        ),
        (
            "Shopping",
            (
                "AMAZON",
                "FLIPKART",
                "MYNTRA",
                "SHOP",
                "SHOPMART",
                "MART",
                "MALL",
                "RETAIL",
                "STORE",
                "BAZAAR",
            ),
        ),
        (
            "EMI & Loans",
            (
                "EMI",
                "LOAN",
                "VEHICLELOAN",
                "HOME LOAN",
                "HL ",
                "PERSONAL LOAN",
            ),
        ),
        (
            "Credit Card Payment",
            (
                "CREDITCARD",
                "CREDIT CARD",
                "CC9876",
                "MOPSOTHDRCARD",
            ),
        ),
        (
            "Cash Withdrawal",
            (
                "ATM",
                "ATL/",
                "CASH WDL",
                "CASH WITHDRAW",
            ),
        ),
        (
            "Vehicle",
            (
                "MOTOR",
                "VEHICLE",
                "APEX MOTORS",
                "SERVICE CENTER",
                "GARAGE",
            ),
        ),
        (
            "Transfers",
            (
                "UPI",
                "PAYTM",
                "PHONEPE",
                "GPAY",
                "GOOGLEPAY",
                "IMPS",
                "NEFT DR",
                "RTGS",
                "MB:",
            ),
        ),
        (
            "Bank Charges",
            (
                "CHARGE",
                "FEE",
                "PENALTY",
                "MIN BAL",
                "SMS ALERT",
            ),
        ),
    ]

    for category, keywords in category_rules:
        if has_keyword(desc, keywords):
            if not explain:
                return category
            matched_keyword = next(keyword for keyword in keywords if keyword in desc)
            return {"category": category, "matched_keyword": matched_keyword}

    if explain:
        return {"category": "Others", "matched_keyword": None}
    return "Others"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(
        password.encode("utf-8"),
        bcrypt.gensalt(),
    ).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return bcrypt.checkpw(
        plain_password.encode("utf-8"),
        hashed_password.encode("utf-8"),
    )


def _get_client_ip(request: Optional[Request]) -> str:
    """Use the ASGI connection peer address; never trust arbitrary X-Forwarded-For headers."""
    client = getattr(request, "client", None) if request is not None else None
    host = getattr(client, "host", None)
    if isinstance(host, str) and host.strip():
        return host.strip().lower()
    return "unknown"


def _rate_limit_bucket_key(bucket_type: str, identifier: str) -> str:
    """Derive a domain-separated HMAC-SHA256 digest without storing raw PII."""
    message = f"{bucket_type}:{identifier}".encode("utf-8")
    return hmac.new(_RATE_LIMIT_HMAC_KEY, message, hashlib.sha256).hexdigest()


def _retry_after_seconds(locked_until: datetime, now: datetime) -> int:
    delta = (locked_until - now).total_seconds()
    return max(1, int(ceil(delta)))


def _raise_rate_limited(locked_until: datetime, now: datetime, detail: str):
    retry_after = _retry_after_seconds(locked_until, now)
    raise HTTPException(
        status_code=429,
        detail=detail,
        headers={"Retry-After": str(retry_after)},
    )


def _check_rate_limits(conn, bucket_keys: list[str], now: datetime, detail: str, unavailable_detail: str):
    try:
        with conn.cursor() as rl_cur:
            rl_cur.execute(
                """
                SELECT locked_until
                FROM login_rate_limits
                WHERE bucket_key = ANY(%s)
                  AND locked_until IS NOT NULL
                  AND locked_until > %s
                """,
                (bucket_keys, now),
            )
            active_locks = [row[0] for row in rl_cur.fetchall() if row and row[0] is not None]
    except HTTPException:
        raise
    except Exception:
        logger.exception("Rate-limit check failed")
        raise HTTPException(status_code=503, detail=unavailable_detail)
    if active_locks:
        _raise_rate_limited(max(active_locks), now, detail)


def _cleanup_expired_rate_limits(conn, now: datetime):
    """Best-effort bounded cleanup using SKIP LOCKED so contention never rolls back counters."""
    cleanup_cutoff = now - timedelta(seconds=RATE_LIMIT_RETENTION_SECONDS)
    try:
        with conn.cursor() as cleanup_cur:
            cleanup_cur.execute(
                """
                DELETE FROM login_rate_limits
                WHERE bucket_key IN (
                    SELECT bucket_key
                    FROM login_rate_limits
                    WHERE updated_at < %s
                      AND (locked_until IS NULL OR locked_until <= %s)
                    ORDER BY updated_at ASC
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                )
                """,
                (cleanup_cutoff, now, RATE_LIMIT_CLEANUP_BATCH_SIZE),
            )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.warning("Best-effort expired rate-limit cleanup skipped due to contention or error")


def _record_rate_limit_failure(
    conn,
    buckets: list[tuple[str, str, int]],
    now: datetime,
    lock_detail: str,
    unavailable_detail: str,
):
    """Atomically increment failure buckets, commit fail-closed, then prune expired rows best-effort."""
    lock_until_candidate = now + timedelta(seconds=RATE_LIMIT_WINDOW_SECONDS)
    triggered_locks = []
    try:
        with conn.cursor() as rl_cur:
            for bucket_key, bucket_type, max_failures in buckets:
                rl_cur.execute(
                    """
                    INSERT INTO login_rate_limits (
                        bucket_key, bucket_type, failed_count, window_started_at, locked_until, updated_at
                    )
                    VALUES (%s, %s, 1, %s, NULL, %s)
                    ON CONFLICT (bucket_key) DO UPDATE SET
                        failed_count = CASE
                            WHEN login_rate_limits.locked_until IS NOT NULL
                                 AND login_rate_limits.locked_until > %s
                                THEN login_rate_limits.failed_count
                            WHEN login_rate_limits.window_started_at + (%s * INTERVAL '1 second') <= %s
                                THEN 1
                            ELSE login_rate_limits.failed_count + 1
                        END,
                        window_started_at = CASE
                            WHEN login_rate_limits.locked_until IS NOT NULL
                                 AND login_rate_limits.locked_until > %s
                                THEN login_rate_limits.window_started_at
                            WHEN login_rate_limits.window_started_at + (%s * INTERVAL '1 second') <= %s
                                THEN %s
                            ELSE login_rate_limits.window_started_at
                        END,
                        locked_until = CASE
                            WHEN login_rate_limits.locked_until IS NOT NULL
                                 AND login_rate_limits.locked_until > %s
                                THEN login_rate_limits.locked_until
                            WHEN (
                                CASE
                                    WHEN login_rate_limits.window_started_at + (%s * INTERVAL '1 second') <= %s
                                        THEN 1
                                    ELSE login_rate_limits.failed_count + 1
                                END
                            ) >= %s
                                THEN %s
                            ELSE NULL
                        END,
                        updated_at = %s
                    RETURNING failed_count, locked_until
                    """,
                    (
                        bucket_key, bucket_type, now, now,
                        now,
                        RATE_LIMIT_WINDOW_SECONDS, now,
                        now,
                        RATE_LIMIT_WINDOW_SECONDS, now, now,
                        now,
                        RATE_LIMIT_WINDOW_SECONDS, now,
                        max_failures, lock_until_candidate,
                        now,
                    ),
                )
                row = rl_cur.fetchone()
                if row and row[1] is not None and row[1] > now:
                    triggered_locks.append(row[1])
        conn.commit()
    except HTTPException:
        raise
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.exception("Rate-limit failure update failed")
        raise HTTPException(status_code=503, detail=unavailable_detail)
    # Run cleanup only after the failure increment is durably committed.
    _cleanup_expired_rate_limits(conn, now)
    if triggered_locks:
        _raise_rate_limited(max(triggered_locks), now, lock_detail)


def _clear_rate_limit_bucket(conn, bucket_key: str, unavailable_detail: str, *, commit: bool = True):
    try:
        with conn.cursor() as rl_cur:
            rl_cur.execute(
                "DELETE FROM login_rate_limits WHERE bucket_key = %s",
                (bucket_key,),
            )
        if commit:
            conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.exception("Rate-limit reset failed")
        raise HTTPException(status_code=503, detail=unavailable_detail)
    
def generate_password_reset_token() -> tuple[str, str]:
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(
        raw_token.encode("utf-8")
    ).hexdigest()

    return raw_token, token_hash


PASSWORD_RESET_GENERIC_MESSAGE = (
    "If an account exists for this email, a password reset link has been sent."
)
# Match the token lifetime so a later request cannot invalidate a still-valid
# link by replacing it during its 15-minute validity window.
PASSWORD_RESET_COOLDOWN_SECONDS = 15 * 60
PASSWORD_RESET_LOCK_NAMESPACE = 0x455850


def build_password_reset_url(raw_token: str) -> str:
    parsed = urlsplit(PASSWORD_RESET_URL)
    local_hosts = {"localhost", "127.0.0.1", "::1"}
    is_secure = parsed.scheme == "https" or (
        parsed.scheme == "http" and parsed.hostname in local_hosts
    )
    if not is_secure or not parsed.netloc or parsed.username or parsed.password:
        raise RuntimeError("PASSWORD_RESET_URL must be HTTPS, except for local development")

    query = [(key, value) for key, value in parse_qsl(parsed.query) if key != "reset_token"]
    query.append(("reset_token", raw_token))
    return urlunsplit((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        urlencode(query),
        parsed.fragment,
    ))


def send_password_reset_email(recipient: str, raw_token: str) -> None:
    if not RESEND_API_KEY or not RESEND_FROM_EMAIL or not PASSWORD_RESET_URL:
        raise RuntimeError("Password reset email configuration is incomplete")

    reset_url = build_password_reset_url(raw_token)
    resend.api_key = RESEND_API_KEY
    resend.Emails.send({
        "from": RESEND_FROM_EMAIL,
        "to": [recipient],
        "subject": "Reset your Expense Intelligence password",
        "html": (
            "<p>We received a request to reset your password.</p>"
            f'<p><a href="{escape(reset_url, quote=True)}">Reset your password</a></p>'
            "<p>This link expires in 15 minutes. If you did not request it, "
            "you can ignore this email.</p>"
        ),
        "text": (
            "We received a request to reset your password.\n\n"
            f"Reset your password: {reset_url}\n\n"
            "This link expires in 15 minutes. If you did not request it, "
            "you can ignore this email."
        ),
    })


def finalize_password_reset_email_attempt(
    user_id: int,
    token_hash: str,
    delivered: bool,
) -> None:
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        if delivered:
            cursor.execute(
                """
                UPDATE password_reset_tokens
                SET used_at = NOW()
                WHERE user_id = %s
                  AND token_hash <> %s
                  AND used_at IS NULL
                """,
                (user_id, token_hash),
            )
        else:
            cursor.execute(
                """
                UPDATE password_reset_tokens
                SET used_at = NOW()
                WHERE token_hash = %s
                  AND used_at IS NULL
                """,
                (token_hash,),
            )
        conn.commit()
    except Exception:
        if conn is not None:
            conn.rollback()
        logger.warning("Password reset token finalization failed")
    finally:
        if cursor is not None:
            cursor.close()
        if conn is not None:
            conn.close()


def deliver_password_reset_email(
    recipient: str,
    raw_token: str,
    user_id: int,
    token_hash: str,
) -> None:
    try:
        send_password_reset_email(recipient, raw_token)
    except Exception:
        # The cooldown attempt is already committed. Mark only this newly
        # created token unusable, leaving any previously delivered link intact.
        logger.warning("Password reset email delivery failed")
        finalize_password_reset_email_attempt(user_id, token_hash, delivered=False)
        return

    finalize_password_reset_email_attempt(user_id, token_hash, delivered=True)

def create_access_token(user_id: int, token_version: Optional[int] = None) -> str:
    if token_version is None:
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT token_version FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=401, detail="User not found")
                token_version = row[0]
        finally:
            conn.close()

    expires_at = datetime.now(timezone.utc) + timedelta(
        minutes=JWT_EXPIRATION_MINUTES
    )

    payload = {
        "sub": str(user_id),
        "token_version": token_version,
        "exp": expires_at,
    }

    return jwt.encode(
        payload,
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    
def _authenticate_principal(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials],
) -> AuthenticatedPrincipal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Bearer authentication is required", headers={"WWW-Authenticate": "Bearer"})
    token = credentials.credentials

    try:
        payload = jwt.decode(
            token,
            JWT_SECRET_KEY,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub", "token_version"]},
        )

        user_id = payload.get("sub")
        token_version = payload.get("token_version")

        if (
            not isinstance(user_id, str)
            or not user_id.isdecimal()
            or not isinstance(token_version, int)
            or isinstance(token_version, bool)
            or token_version < 0
        ):
            raise HTTPException(
                status_code=401,
                detail="Invalid authentication token",
            )

        user_id = int(user_id)
        conn, created_for_auth = _request_connection(request)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT token_version, role, is_active, name, email
                    FROM users
                    WHERE id = %s
                    """,
                    (user_id,),
                )
                row = cur.fetchone()
        except Exception:
            if created_for_auth:
                try:
                    conn.rollback()
                finally:
                    conn.close()
                    request.state.db_connection = None
            raise

        def close_failed_auth_connection():
            if created_for_auth:
                try:
                    conn.rollback()
                finally:
                    conn.close()
                    request.state.db_connection = None

        if not row:
            close_failed_auth_connection()
            raise HTTPException(status_code=401, detail="Invalid authentication token")
        current_version, role, is_active, name, email = row
        if token_version != current_version:
            close_failed_auth_connection()
            raise HTTPException(status_code=401, detail="Authentication token has been invalidated")
        if is_active is not True:
            close_failed_auth_connection()
            raise HTTPException(status_code=401, detail="Account is inactive")
        if role not in {"user", "admin"}:
            close_failed_auth_connection()
            raise HTTPException(status_code=401, detail="Account role is invalid")
        return AuthenticatedPrincipal(user_id, name, email, role, is_active)

    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=401,
            detail="Authentication token has expired",
        )

    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise HTTPException(
            status_code=401,
            detail="Invalid authentication token",
        )


def get_current_principal(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> AuthenticatedPrincipal:
    return _authenticate_principal(request, credentials)


def get_current_user_id(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> int:
    """Compatibility dependency for existing user-scoped handlers."""
    return _authenticate_principal(request, credentials).user_id


def require_admin(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
) -> AuthenticatedPrincipal:
    if principal.role != "admin":
        conn = getattr(request.state, "db_connection", None)
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                logger.warning("Database rollback failed while rejecting non-admin access")
            try:
                conn.close()
            except Exception:
                logger.warning("Database close failed while rejecting non-admin access")
            request.state.db_connection = None
        raise HTTPException(status_code=403, detail="Administrator access is required")
    return principal


def set_user_role(cur, user_id: int, role: str):
    """Update a user's role and invalidate every existing session."""
    if role not in {"user", "admin"}:
        raise ValueError("role must be user or admin")
    cur.execute(
        "UPDATE users SET role = %s, token_version = token_version + 1 WHERE id = %s RETURNING id",
        (role, user_id),
    )
    return cur.fetchone()


def set_user_active_status(cur, user_id: int, is_active: bool):
    """Update account activation and invalidate every existing session."""
    if not isinstance(is_active, bool):
        raise ValueError("is_active must be a boolean")
    cur.execute(
        "UPDATE users SET is_active = %s, token_version = token_version + 1 WHERE id = %s RETURNING id",
        (is_active, user_id),
    )
    return cur.fetchone()


# -------------------------------
# Root
# -------------------------------
@app.get("/")
def root():
    return {"status": "Expense Intelligence API Running"}


# -------------------------------
# Auth Endpoints
# -------------------------------
@app.post("/signup", response_model=SignupResponse)
def signup(user: SignupRequest, db=Depends(get_db)):
    conn, cur = db
    name = user.name.strip()
    email = normalize_email(user.email)
    validate_required_text(name, "Name", min_length=2)
    validate_required_text(user.password, "Password", min_length=6)

    try:
        hashed_pw = hash_password(user.password)
        cur.execute(
            """
            INSERT INTO users (name, email, password_hash, account_currency)
            VALUES (%s, %s, %s, 'INR') RETURNING id
            """,
            (name, email, hashed_pw),
        )
        user_id = cur.fetchone()[0]
        conn.commit()

        logger.info("New user signed up (user_id=%s)", user_id)
        return {"status": "success", "user_id": user_id}

    except HTTPException:
        raise

    except Exception as exc:
        conn.rollback()
        if getattr(exc, "pgcode", None) == "23505":
            raise HTTPException(status_code=409, detail="Email already registered")
        logger.exception("Signup failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@app.post("/login", response_model=LoginResponse)
def login(user: LoginRequest, db=Depends(get_db), request: Request = None):
    conn, cur = db
    email = normalize_email(user.email)
    validate_required_text(user.password, "Password")
    if ENABLE_IP_RATE_LIMIT:
        client_ip = _get_client_ip(request)
        ip_email_key = _rate_limit_bucket_key("login_ip_email", f"{client_ip}\x00{email}")
        ip_key = _rate_limit_bucket_key("login_ip", client_ip)
        check_keys = [ip_email_key, ip_key]
        login_buckets = [
            (ip_email_key, "login_ip_email", RATE_LIMIT_LOGIN_IP_EMAIL_MAX_FAILURES),
            (ip_key, "login_ip", RATE_LIMIT_LOGIN_IP_MAX_FAILURES),
        ]
    else:
        # Without trusted proxy headers, enforce HMAC per-email login throttling
        # only so users behind Render's proxy never share one global IP lockout.
        ip_email_key = _rate_limit_bucket_key("login_ip_email", email)
        check_keys = [ip_email_key]
        login_buckets = [
            (ip_email_key, "login_ip_email", RATE_LIMIT_LOGIN_IP_EMAIL_MAX_FAILURES),
        ]
    now = datetime.now(timezone.utc)
    unavailable_msg = "Authentication service temporarily unavailable. Please try again shortly."
    locked_msg = "Too many failed sign-in attempts. Please wait and try again."

    _check_rate_limits(conn, check_keys, now, locked_msg, unavailable_msg)

    try:
        cur.execute(
            "SELECT id, name, password_hash, is_active, token_version FROM users WHERE email = %s",
            (email,),
        )
        row = cur.fetchone()

        if not row:
            verify_password(user.password, _DUMMY_PASSWORD_HASH)
            _record_rate_limit_failure(conn, login_buckets, now, locked_msg, unavailable_msg)
            raise HTTPException(status_code=401, detail="Invalid email or password")

        user_id, name, stored_hash, is_active, token_version = row

        if is_active is not True:
            verify_password(user.password, _DUMMY_PASSWORD_HASH)
            _record_rate_limit_failure(conn, login_buckets, now, locked_msg, unavailable_msg)
            raise HTTPException(status_code=401, detail="Invalid email or password")

        if not verify_password(user.password, stored_hash):
            _record_rate_limit_failure(conn, login_buckets, now, locked_msg, unavailable_msg)
            raise HTTPException(status_code=401, detail="Invalid email or password")

        # Clear only the active login failure bucket so unrelated accounts remain protected.
        _clear_rate_limit_bucket(conn, ip_email_key, unavailable_msg, commit=True)

        logger.info("User logged in (user_id=%s)", user_id)
        access_token = create_access_token(user_id, token_version)
        return {"status": "success", "user_id": user_id, "name": name, "access_token": access_token}

    except HTTPException:
        raise

    except Exception:
        logger.exception("Login failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@app.post("/logout", response_model=StatusMessage)
def logout(user_id: int = Depends(get_current_user_id), db=Depends(get_db)):
    conn, cur = db
    try:
        cur.execute(
            """
            UPDATE users
            SET token_version = token_version + 1
            WHERE id = %s
            RETURNING id
            """,
            (user_id,),
        )
        if not cur.fetchone():
            conn.rollback()
            raise HTTPException(status_code=401, detail="User no longer exists")

        conn.commit()
        return {"message": "Logged out; server-side sessions have been revoked."}
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        logger.exception("Server-side logout failed for user %s", user_id)
        raise HTTPException(
            status_code=500,
            detail="Server-side logout failed; the token may remain valid.",
        )


@app.get("/me", response_model=MeOut)
def get_me(
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
    _db=Depends(get_db),
):
    return {
        "id": principal.user_id,
        "name": principal.name,
        "email": principal.email,
        "role": principal.role,
        "is_active": principal.is_active,
    }


@app.get("/admin/overview", response_model=AdminOverviewOut)
def admin_overview(
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db=Depends(get_db),
):
    _conn, cur = db
    try:
        cur.execute(
            """
            SELECT
                (SELECT count(*) FROM users),
                (SELECT count(*) FROM users WHERE is_active = TRUE),
                (SELECT count(*) FROM users WHERE is_active = FALSE),
                (SELECT count(*) FROM users WHERE role = 'admin'),
                (SELECT count(*) FROM transactions)
            """
        )
        total_users, active_users, inactive_users, admin_users, total_transactions = cur.fetchone()
        return {
            "total_users": total_users,
            "active_users": active_users,
            "inactive_users": inactive_users,
            "admin_users": admin_users,
            "total_transactions": total_transactions,
        }
    except Exception:
        logger.exception("Admin overview aggregation failed")
        raise HTTPException(status_code=500, detail="Admin overview could not be loaded")


@app.get("/admin/users", response_model=AdminUsersOut)
def admin_users(
    search: Optional[str] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db=Depends(get_db),
):
    _conn, cur = db
    try:
        where = ""
        params = ()
        if search and search.strip():
            where = " WHERE name ILIKE %s OR email ILIKE %s"
            pattern = f"%{search.strip()}%"
            params = (pattern, pattern)

        cur.execute("SELECT count(*) FROM users" + where, params)
        total = cur.fetchone()[0]
        cur.execute(
            "SELECT id, name, email, role, is_active FROM users"
            + where
            + " ORDER BY id ASC LIMIT %s OFFSET %s",
            params + (limit, offset),
        )
        users = [
            {"id": row[0], "name": row[1], "email": row[2], "role": row[3], "is_active": row[4]}
            for row in cur.fetchall()
        ]
        return {"users": users, "total": total, "limit": limit, "offset": offset}
    except Exception:
        logger.exception("Admin user listing failed")
        raise HTTPException(status_code=500, detail="Admin user listing could not be loaded")

# -------------------------------
# Password Reset
# -------------------------------
@app.post("/forgot-password", response_model=StatusMessage)
def forgot_password(
    request: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db=Depends(get_db),
):
    conn, cur = db
    email = normalize_email(request.email)

    try:
        cur.execute(
            "SELECT id FROM users WHERE email = %s",
            (email,),
        )
        row = cur.fetchone()

        if not row:
            return {"message": PASSWORD_RESET_GENERIC_MESSAGE}

        user_id = row[0]

        # Serialize reset requests for this user without taking the users row
        # lock: reset_password locks the token row before updating users.
        cur.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (PASSWORD_RESET_LOCK_NAMESPACE, user_id),
        )

        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM password_reset_tokens
                WHERE user_id = %s
                  AND (
                      created_at > NOW() - (%s * INTERVAL '1 second')
                      OR (used_at IS NULL AND expires_at > NOW())
                  )
            )
            """,
            (user_id, PASSWORD_RESET_COOLDOWN_SECONDS),
        )
        recent_request = cur.fetchone()
        if recent_request and recent_request[0]:
            # Commit to release the transaction-scoped advisory lock.
            # In particular, leave any previously delivered reset link valid.
            conn.commit()
            return {"message": PASSWORD_RESET_GENERIC_MESSAGE}

        raw_token, token_hash = generate_password_reset_token()

        expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)

        cur.execute(
            """
            INSERT INTO password_reset_tokens (
                user_id,
                token_hash,
                expires_at
            )
            VALUES (%s, %s, %s)
            """,
            (user_id, token_hash, expires_at),
        )
        # Commit the attempt before delivery so provider failures cannot roll
        # back the per-account cooldown. The raw token is never stored.
        conn.commit()
        background_tasks.add_task(
            deliver_password_reset_email,
            email,
            raw_token,
            user_id,
            token_hash,
        )

        return {"message": PASSWORD_RESET_GENERIC_MESSAGE}

    except Exception:
        conn.rollback()
        logger.exception("Forgot-password request failed")
        raise HTTPException(
            status_code=500,
            detail="Internal server error",
        )

# -------------------------------
# Reset Password
# -------------------------------
@app.post("/reset-password", response_model=StatusMessage)
def reset_password(
    request: ResetPasswordRequest,
    db=Depends(get_db),
):
    conn, cur = db

    try:
        validate_required_text(
            request.token,
            "Reset token",
        )

        validate_required_text(
            request.new_password,
            "Password",
            min_length=8,
        )

        token_hash = hashlib.sha256(
            request.token.encode("utf-8")
        ).hexdigest()

        # Claim and consume in one statement. PostgreSQL row locking ensures
        # concurrent requests cannot both claim the same unused token.
        cur.execute(
            """
            UPDATE password_reset_tokens
            SET used_at = NOW()
            WHERE token_hash = %s
              AND used_at IS NULL
              AND expires_at > NOW()
            RETURNING id, user_id
            """,
            (token_hash,),
        )

        row = cur.fetchone()

        if not row:
            raise HTTPException(
                status_code=400,
                detail="Invalid or expired password reset token",
            )

        _reset_token_id, user_id = row

        new_password_hash = hash_password(
            request.new_password
        )

        cur.execute(
            """
            UPDATE users
            SET password_hash = %s,
                token_version = token_version + 1
            WHERE id = %s
            """,
            (new_password_hash, user_id),
        )

        conn.commit()

        logger.info(
            "Password reset completed for user_id=%s",
            user_id,
        )

        return {
            "message": "Password has been reset successfully."
        }

    except HTTPException:
        conn.rollback()
        raise

    except Exception:
        conn.rollback()
        logger.exception("Password reset failed")
        raise HTTPException(
            status_code=500,
            detail="Internal server error",
        )

# -------------------------------
# File Upload
# -------------------------------
def _parse_uploaded_statement(filename, content):
    extension = os.path.splitext(filename.lower())[1]
    if extension != ".pdf":
        try:
            return parse_statement_file(
                filename,
                content,
                maximum_rows=MAX_UPLOAD_ROWS,
                allow_invalid_rows=True,
            )
        except StatementParseError as exc:
            raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc

    extracted_text, extracted_rows = extract_pdf_transactions(content)
    if not extracted_rows:
        raise HTTPException(
            status_code=422,
            detail="No supported transactions were found in this PDF. Scanned PDFs are not supported.",
        )
    transactions = []
    invalid_rows = []
    for row_number, row in enumerate(extracted_rows, start=1):
        txn_date = parse_indian_date(row.get("date"))
        description = str(row.get("description") or "").strip()
        amount = parse_indian_amount(row.get("amount"))
        reasons = []
        if txn_date is None:
            reasons.append("Date is missing or not recognized.")
        if not description:
            reasons.append("Description is missing.")
        if amount is None:
            reasons.append("Amount is missing, invalid, or has an ambiguous sign.")
        if reasons:
            original_row = {
                "date": str(row.get("date") or ""),
                "description": description,
                "amount": str(row.get("amount") or ""),
            }
            invalid_rows.append({
                "row_number": row_number,
                **original_row,
                "original": original_row,
                "reasons": reasons,
                "reason": " ".join(reasons),
            })
            continue
        transactions.append({
            "row_number": row_number,
            "date": txn_date,
            "description": description,
            "amount": round(float(amount), 2),
            "source_transaction_id": None,
        })
    if not transactions and not invalid_rows:
        raise HTTPException(status_code=422, detail="No supported transactions were found in this PDF.")
    if len(extracted_rows) > MAX_UPLOAD_ROWS:
        raise HTTPException(status_code=413, detail=f"PDF exceeds the {MAX_UPLOAD_ROWS}-transaction limit")
    period_start, period_end = extract_statement_period(extracted_text)
    return StatementParseResult(
        transactions,
        currency_hint(extracted_text),
        len(extracted_rows),
        len(invalid_rows),
        invalid_rows,
        statement_period_start=period_start,
        statement_period_end=period_end,
        statement_period_source="extracted_metadata" if period_start and period_end else None,
    )


def _decode_row_numbers(value, field_name):
    try:
        values = json.loads(value or "[]")
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a JSON list of row numbers") from None
    if not isinstance(values, list) or any(isinstance(item, bool) or not isinstance(item, int) or item < 1 for item in values):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a JSON list of positive row numbers")
    if len(values) != len(set(values)):
        raise HTTPException(status_code=400, detail=f"{field_name} contains duplicate row numbers")
    return set(values)


def _decode_corrections(value):
    try:
        raw_corrections = json.loads(value or "{}")
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Corrections must be a JSON object keyed by row number") from None
    if not isinstance(raw_corrections, dict):
        raise HTTPException(status_code=400, detail="Corrections must be a JSON object keyed by row number")
    corrections = {}
    for raw_row_number, values in raw_corrections.items():
        if not isinstance(raw_row_number, str) or not re.fullmatch(r"[1-9]\d*", raw_row_number):
            raise HTTPException(status_code=400, detail="Correction row numbers must be positive integers")
        row_number = int(raw_row_number)
        if row_number < 1 or row_number in corrections or not isinstance(values, dict):
            raise HTTPException(status_code=400, detail="Correction rows or values are invalid")
        if set(values) - {"date", "description", "amount"}:
            raise HTTPException(status_code=400, detail="Only date, description, and amount can be corrected")
        validated_values = {}
        for field_name, field_value in values.items():
            if field_name in {"date", "description"}:
                if not isinstance(field_value, str):
                    raise HTTPException(status_code=400, detail=f"Correction value for {field_name} must be a string")
                validated_values[field_name] = field_value
            elif isinstance(field_value, str):
                validated_values[field_name] = field_value
            elif (
                isinstance(field_value, (int, float))
                and not isinstance(field_value, bool)
                and isfinite(float(field_value))
            ):
                validated_values[field_name] = str(field_value)
            else:
                raise HTTPException(status_code=400, detail="Correction value for amount must be a string or finite number")
        corrections[row_number] = validated_values
    return corrections


def _resolve_statement_review(parsed, corrections, excluded_invalid_rows):
    invalid_by_row = {row["row_number"]: row for row in parsed.invalid_rows}
    if not set(corrections) <= set(invalid_by_row):
        raise HTTPException(status_code=400, detail="A correction refers to a row that is not invalid in this upload")
    if not excluded_invalid_rows <= set(invalid_by_row):
        raise HTTPException(status_code=400, detail="An excluded row is not invalid in this upload")
    if set(corrections) & excluded_invalid_rows:
        raise HTTPException(status_code=400, detail="A row cannot be corrected and excluded at the same time")

    transactions = list(parsed.transactions)
    unresolved = []
    corrected_count = 0
    for row_number, row in invalid_by_row.items():
        if row_number in excluded_invalid_rows:
            continue
        changes = corrections.get(row_number)
        original_values = row.get("original") or {
            "date": row.get("date", ""),
            "description": row.get("description", ""),
            "amount": row.get("amount", ""),
        }
        if changes is None:
            unresolved.append({**row, "original": original_values})
            continue
        txn_date = parse_indian_date(changes.get("date", row.get("date")))
        description = str(changes.get("description", row.get("description", ""))).strip()
        amount = parse_indian_amount(changes.get("amount", row.get("amount")))
        reasons = []
        if txn_date is None:
            reasons.append("Date is missing or not recognized.")
        if not description:
            reasons.append("Description is missing.")
        if amount is None:
            reasons.append("Amount is missing, invalid, or has an ambiguous sign.")
        if reasons:
            unresolved.append({
                "row_number": row_number,
                "date": changes.get("date", row.get("date", "")),
                "description": description,
                "amount": changes.get("amount", row.get("amount", "")),
                "original": original_values,
                "reasons": reasons,
                "reason": " ".join(reasons),
            })
            continue
        transactions.append({
            "row_number": row_number,
            "date": txn_date,
            "description": description,
            "amount": round(float(amount), 2),
            "source_transaction_id": None,
        })
        corrected_count += 1
    transactions.sort(key=lambda transaction: transaction["row_number"])
    return transactions, unresolved, corrected_count


def _transaction_fingerprint(transaction):
    description = unicodedata.normalize("NFKD", str(transaction.get("description") or ""))
    description = "".join(character for character in description if not unicodedata.combining(character)).casefold()
    description = re.sub(r"[^\w]+", " ", description, flags=re.UNICODE).strip()
    return (
        parse_indian_date(transaction.get("date")),
        description,
        round(float(transaction.get("amount") or 0), 2),
    )


def _duplicate_candidates(cur, user_id, transactions, *, compare_existing):
    existing_fingerprints = set()
    if compare_existing and transactions:
        dates = [transaction["date"] for transaction in transactions]
        cur.execute(
            """
            SELECT date, description, amount
            FROM transactions
            WHERE user_id = %s AND date BETWEEN %s AND %s
            """,
            (user_id, min(dates), max(dates)),
        )
        existing_fingerprints = {
            _transaction_fingerprint({"date": row[0], "description": row[1], "amount": row[2]})
            for row in cur.fetchall()
        }

    candidates = []
    first_incoming_row = {}
    for transaction in transactions:
        fingerprint = _transaction_fingerprint(transaction)
        prior_row = first_incoming_row.get(fingerprint)
        if fingerprint in existing_fingerprints:
            reason = "Date, normalized description, and amount match an existing transaction. This may still be a legitimate repeat."
        elif prior_row is not None:
            reason = f"Date, normalized description, and amount match another uploaded row (row {prior_row}). This may still be a legitimate repeat."
        else:
            first_incoming_row[fingerprint] = transaction["row_number"]
            continue
        candidates.append({
            "row_number": transaction["row_number"],
            "date": transaction["date"].isoformat(),
            "description": transaction["description"],
            "amount": transaction["amount"],
            "reason": reason,
        })
    return candidates


def _serialize_transactions(transactions):
    return [
        {**transaction, "date": transaction["date"].isoformat()}
        for transaction in transactions
    ]


def _resolve_upload_coverage(parsed, coverage_start_raw, coverage_end_raw):
    start_text = coverage_start_raw.strip() if isinstance(coverage_start_raw, str) else ""
    end_text = coverage_end_raw.strip() if isinstance(coverage_end_raw, str) else ""
    if bool(start_text) != bool(end_text):
        raise HTTPException(
            status_code=400,
            detail="Provide both statement coverage start and end dates.",
        )
    if start_text and end_text:
        try:
            period_start = date.fromisoformat(start_text)
            period_end = date.fromisoformat(end_text)
        except ValueError:
            raise HTTPException(
                status_code=422,
                detail="Statement coverage dates must use YYYY-MM-DD format.",
            ) from None
        if period_end < period_start:
            raise HTTPException(
                status_code=422,
                detail="Statement coverage end date must be on or after the start date.",
            )
        if (
            parsed.statement_period_source == "extracted_metadata"
            and parsed.statement_period_start == period_start
            and parsed.statement_period_end == period_end
        ):
            return period_start, period_end, "extracted_metadata"
        return period_start, period_end, "user_confirmed"
    if (
        parsed.statement_period_source == "extracted_metadata"
        and parsed.statement_period_start is not None
        and parsed.statement_period_end is not None
    ):
        return (
            parsed.statement_period_start,
            parsed.statement_period_end,
            "extracted_metadata",
        )
    return None, None, None


@app.post("/upload", response_model=UploadResponse)
async def upload_file(
    user_id: int = Depends(get_current_user_id),
    file: UploadFile = File(...),
    db=Depends(get_db),
    mode: str = Form("append"),
    confirm_replace: bool = Form(False),
    confirm_inr: bool = Form(False),
    preview_only: bool = Form(False),
    confirm_exclusions: bool = Form(False),
    corrections_json: str = Form("{}"),
    exclude_invalid_rows_json: str = Form("[]"),
    exclude_duplicate_rows_json: str = Form("[]"),
    coverage_start: Optional[str] = Form(None),
    coverage_end: Optional[str] = Form(None),
):
    conn, cur = db
    writes_started = False
    lock_acquired = False
    # FastAPI supplies these Form defaults for HTTP requests; normalize them for
    # direct endpoint calls used by focused unit tests.
    if not isinstance(mode, str):
        mode = "append"
    if not isinstance(confirm_replace, bool):
        confirm_replace = False
    if not isinstance(confirm_inr, bool):
        confirm_inr = False
    if not isinstance(preview_only, bool):
        preview_only = False
    if not isinstance(confirm_exclusions, bool):
        confirm_exclusions = False
    if not isinstance(corrections_json, str):
        corrections_json = "{}"
    if not isinstance(exclude_invalid_rows_json, str):
        exclude_invalid_rows_json = "[]"
    if not isinstance(exclude_duplicate_rows_json, str):
        exclude_duplicate_rows_json = "[]"
    if not isinstance(coverage_start, str):
        coverage_start = None
    if not isinstance(coverage_end, str):
        coverage_end = None
    logger.info("Statement upload request for authenticated user %s", user_id)
    try:
        if not file.filename:
            raise HTTPException(status_code=400, detail="Uploaded file must have a name")
        filename = file.filename.strip()
        extension = os.path.splitext(filename.lower())[1]
        if extension not in {".csv", ".xls", ".xlsx", ".tsv", ".html", ".htm", ".pdf"}:
            raise HTTPException(status_code=400, detail="Unsupported file type. Use CSV, XLS, XLSX, TSV, HTML, HTM, or text-based PDF.")
        if mode not in {"append", "replace"}:
            raise HTTPException(status_code=400, detail="Import mode must be append or replace")
        upload_bytes = await file.read(MAX_UPLOAD_SIZE_BYTES + 1)
        if len(upload_bytes) > MAX_UPLOAD_SIZE_BYTES:
            raise HTTPException(status_code=413, detail="File exceeds the configured upload size limit")

        parsed = _parse_uploaded_statement(filename, upload_bytes)
        if parsed.rows_seen > MAX_UPLOAD_ROWS or len(parsed.transactions) > MAX_UPLOAD_ROWS:
            raise HTTPException(status_code=413, detail=f"Statement exceeds the {MAX_UPLOAD_ROWS:,}-row limit")
        corrections = _decode_corrections(corrections_json)
        excluded_invalid = _decode_row_numbers(exclude_invalid_rows_json, "Excluded invalid rows")
        excluded_duplicates = _decode_row_numbers(exclude_duplicate_rows_json, "Excluded duplicate rows")
        transactions, invalid_rows, corrected_count = _resolve_statement_review(
            parsed,
            corrections,
            excluded_invalid,
        )
        if parsed.source_currency_hint == "foreign":
            raise HTTPException(
                status_code=422,
                detail="This statement appears to use a non-INR currency. Foreign-currency conversion is not supported.",
            )
        cur.execute("SELECT account_currency FROM users WHERE id = %s FOR UPDATE", (user_id,))
        lock_acquired = True
        user_row = cur.fetchone()
        if not user_row:
            raise HTTPException(status_code=401, detail="Authenticated account no longer exists")
        stored_account_currency = user_row[0]
        if stored_account_currency not in (None, "INR"):
            raise HTTPException(
                status_code=409,
                detail="The account currency is incompatible with this INR-only importer.",
            )
        cur.execute("SELECT count(*) FROM transactions WHERE user_id = %s", (user_id,))
        count_row = cur.fetchone()
        try:
            existing_count = int(count_row[0]) if count_row else 0
        except (TypeError, ValueError, IndexError):
            existing_count = 0
        # Require explicit confirmation whenever the persisted account currency
        # is still NULL. Once INR is confirmed and persisted, subsequent imports
        # use that saved value (foreign-currency statements remain rejected).
        currency_confirmation_required = stored_account_currency is None
        candidates = _duplicate_candidates(
            cur,
            user_id,
            transactions,
            compare_existing=mode == "append",
        )
        candidate_rows = {candidate["row_number"] for candidate in candidates}
        if not excluded_duplicates <= candidate_rows:
            raise HTTPException(status_code=400, detail="A selected duplicate row is not a candidate in this upload")
        rows_to_insert = [
            transaction for transaction in transactions
            if transaction["row_number"] not in excluded_duplicates
        ]
        rows_excluded = len(excluded_invalid) + len(excluded_duplicates)
        rows_accepted = len(rows_to_insert)
        rows_valid = len(transactions)
        base_skipped = max(0, parsed.rows_skipped - len(parsed.invalid_rows))
        rows_skipped = base_skipped + rows_excluded + len(invalid_rows)
        total_income = sum(transaction["amount"] for transaction in rows_to_insert if transaction["amount"] > 0)
        total_expenses = sum(abs(transaction["amount"]) for transaction in rows_to_insert if transaction["amount"] < 0)
        period_start, period_end, period_source = _resolve_upload_coverage(
            parsed, coverage_start, coverage_end
        )
        result_payload = {
            "rows_detected": parsed.rows_seen,
            "rows_valid": rows_valid,
            "rows_invalid": len(invalid_rows),
            "rows_corrected": corrected_count,
            "rows_excluded": rows_excluded,
            "rows_accepted": rows_accepted,
            "rows_skipped": rows_skipped,
            "total_income": round(total_income, 2),
            "total_expenses": round(total_expenses, 2),
            "existing_transactions": existing_count,
            "account_currency": stored_account_currency,
            "currency_persisted": False,
            "source_currency_hint": parsed.source_currency_hint,
            "currency_confirmation_required": currency_confirmation_required,
            "invalid_rows": invalid_rows,
            "duplicate_candidates": candidates,
            "excluded_row_numbers": sorted(excluded_invalid | excluded_duplicates),
            "statement_period_start": period_start.isoformat() if period_start else None,
            "statement_period_end": period_end.isoformat() if period_end else None,
            "statement_period_source": period_source,
            "coverage_recorded": False,
            "preview": "text extracted" if extension == ".pdf" else "table parsed",
            "transactions": _serialize_transactions(rows_to_insert),
        }
        if preview_only:
            conn.rollback()
            return {"status": "preview", "rows_loaded": 0, **result_payload}
        if invalid_rows:
            raise HTTPException(
                status_code=422,
                detail=f"{len(invalid_rows)} transaction row(s) remain invalid. Correct or explicitly exclude each row before importing.",
            )
        if currency_confirmation_required and not confirm_inr:
            raise HTTPException(
                status_code=422,
                detail="Confirm the statement and, for Append, existing account history are INR. No currency conversion is performed.",
            )
        if mode == "replace" and not confirm_replace:
            raise HTTPException(status_code=400, detail="Confirm Replace all history before importing")
        if rows_excluded and not confirm_exclusions:
            raise HTTPException(status_code=400, detail="Confirm the rows you chose to exclude before importing")
        if not rows_to_insert:
            raise HTTPException(status_code=422, detail="No accepted transactions remain to import; existing history was preserved.")
        if period_start is None or period_end is None:
            raise HTTPException(
                status_code=422,
                detail="Confirm the statement coverage start and end dates before importing.",
            )
        if any(
            transaction["date"] < period_start or transaction["date"] > period_end
            for transaction in rows_to_insert
        ):
            raise HTTPException(
                status_code=422,
                detail="One or more accepted transactions fall outside the confirmed statement coverage period.",
            )

        cur.execute(
            "SELECT normalized_merchant, category FROM user_merchant_rules WHERE user_id = %s",
            (user_id,),
        )
        merchant_rules = {row[0]: row[1] for row in cur.fetchall()}
        records = []
        for transaction in rows_to_insert:
            category, needs_cat, normalized, source = categorize_for_user(
                transaction["description"], merchant_rules
            )
            records.append(
                (
                    user_id,
                    transaction["date"],
                    transaction["description"],
                    float(transaction["amount"]),
                    category,
                    transaction.get("source_transaction_id"),
                    normalized,
                    needs_cat,
                    source,
                )
            )
        writes_started = True
        currency_persisted = False
        if mode == "replace":
            cur.execute("DELETE FROM transactions WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM user_statement_coverage WHERE user_id = %s", (user_id,))
        if stored_account_currency is None:
            cur.execute(
                "UPDATE users SET account_currency = 'INR' WHERE id = %s AND account_currency IS NULL",
                (user_id,),
            )
            currency_persisted = True
        bulk_insert_transactions(cur, records)
        cur.execute(
            """
            INSERT INTO user_statement_coverage (user_id, period_start, period_end, source)
            VALUES (%s, %s, %s, %s)
            """,
            (user_id, period_start, period_end, period_source),
        )
        conn.commit()
        effective_currency = stored_account_currency or "INR"
        logger.info("Statement import for user %s: %s rows added in %s mode", user_id, len(records), mode)
        return {
            "status": "success",
            "rows_loaded": len(records),
            **{
                **result_payload,
                "account_currency": effective_currency,
                "currency_persisted": currency_persisted,
                "coverage_recorded": True,
            },
        }
    except HTTPException:
        if writes_started or lock_acquired:
            conn.rollback()
        raise
    except Exception:
        conn.rollback()
        logger.exception("Statement import failed")
        raise HTTPException(status_code=500, detail="Statement import failed; existing data was preserved.")


# -------------------------------
# Statement Coverage Endpoints
# -------------------------------
@app.get("/statement-coverage")
def get_statement_coverage(
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    _conn, cur = db
    try:
        cur.execute(
            """
            SELECT period_start, period_end
            FROM user_statement_coverage
            WHERE user_id = %s
            ORDER BY period_start, period_end
            """,
            (user_id,),
        )
        coverage_rows = cur.fetchall()
        cur.execute(
            "SELECT date FROM transactions WHERE user_id = %s",
            (user_id,),
        )
        tx_dates = [row[0] for row in cur.fetchall()]
        return summarize_statement_coverage(coverage_rows, tx_dates)
    except Exception:
        logger.exception("Statement coverage lookup failed")
        raise HTTPException(status_code=500, detail="Statement coverage could not be loaded")


@app.post("/statement-coverage")
def record_zero_transaction_coverage(
    payload: StatementCoverageCreateRequest,
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    """Record confirmed statement coverage for a zero-transaction period."""
    conn, cur = db
    writes_started = False
    try:
        if payload.period_end < payload.period_start:
            raise HTTPException(
                status_code=422,
                detail="Statement coverage end date must be on or after the start date.",
            )
        if not payload.confirm_zero_transactions:
            raise HTTPException(
                status_code=400,
                detail="Confirm that this statement covers the selected period with zero transactions.",
            )
        cur.execute("SELECT id FROM users WHERE id = %s FOR UPDATE", (user_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=401, detail="Authenticated account no longer exists")
        writes_started = True
        cur.execute(
            """
            INSERT INTO user_statement_coverage (user_id, period_start, period_end, source)
            VALUES (%s, %s, %s, 'user_confirmed')
            """,
            (user_id, payload.period_start, payload.period_end),
        )
        conn.commit()
        return {
            "status": "recorded",
            "period_start": payload.period_start.isoformat(),
            "period_end": payload.period_end.isoformat(),
            "source": "user_confirmed",
        }
    except HTTPException:
        if writes_started:
            conn.rollback()
        raise
    except Exception:
        conn.rollback()
        logger.exception("Recording zero-transaction statement coverage failed")
        raise HTTPException(status_code=500, detail="Statement coverage could not be recorded")


# -------------------------------
# Data Management
# -------------------------------
@app.delete("/delete-transactions", response_model=StatusMessage)
def delete_transactions(user_id: int = Depends(get_current_user_id), db=Depends(get_db)):
    conn, cur = db

    try:
        cur.execute("DELETE FROM transactions WHERE user_id = %s", (user_id,))
        cur.execute("DELETE FROM user_statement_coverage WHERE user_id = %s", (user_id,))
        conn.commit()

        logger.info("All transactions deleted for user %s", user_id)
        return {"message": "Transactions deleted successfully"}

    except Exception:
        conn.rollback()
        logger.exception("Delete transactions failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@app.delete("/delete-account", response_model=StatusMessage)
def delete_account(
    confirmation: DeleteAccountRequest,
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    conn, cur = db
    if not isinstance(confirmation.password, str) or not confirmation.password.strip():
        raise HTTPException(status_code=422, detail="Current password is required")

    delete_bucket_key = _rate_limit_bucket_key("delete_account_user", str(user_id))
    now = datetime.now(timezone.utc)
    unavailable_msg = "Account service temporarily unavailable. Account was not deleted."
    locked_msg = "Too many failed password attempts. Please wait and try again."

    _check_rate_limits(conn, [delete_bucket_key], now, locked_msg, unavailable_msg)

    wrong_password = False
    try:
        # Lock the account row while verifying credentials and performing deletion.
        # A concurrent password reset cannot race this destructive operation.
        cur.execute(
            """
            SELECT password_hash
            FROM users
            WHERE id = %s AND is_active IS TRUE
            FOR UPDATE
            """,
            (user_id,),
        )
        row = cur.fetchone()
        if not row or not row[0]:
            raise HTTPException(status_code=401, detail="Account is no longer available")

        try:
            password_matches = verify_password(confirmation.password, row[0])
        except (TypeError, ValueError):
            password_matches = False

        if not password_matches:
            wrong_password = True
            conn.rollback()
        else:
            cur.execute("DELETE FROM user_statement_coverage WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM transactions WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM login_rate_limits WHERE bucket_key = %s", (delete_bucket_key,))
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
            conn.commit()

            logger.info("Account and transactions deleted for user %s", user_id)
            return {"message": "Account deleted successfully"}

    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        logger.exception("Delete account failed")
        raise HTTPException(status_code=500, detail="Internal server error")

    if wrong_password:
        _record_rate_limit_failure(
            conn,
            [(delete_bucket_key, "delete_account_user", RATE_LIMIT_DELETE_ACCOUNT_MAX_FAILURES)],
            now,
            locked_msg,
            unavailable_msg,
        )
        raise HTTPException(status_code=403, detail="Password confirmation failed")


# -------------------------------
# Analytics Endpoints
# -------------------------------
@app.get("/summary", response_model=SummaryOut)
def get_summary(
    range: str = "all",
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    conn, cur = db
    start_date = get_date_filter(range)
    clause, extra_params = build_date_clause(start_date)

    try:
        cur.execute(
            f"""
            SELECT COALESCE(SUM(amount),0),
                   COALESCE(SUM(CASE WHEN amount < 0 THEN amount ELSE 0 END),0),
                   COALESCE(SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END),0)
            FROM transactions
            WHERE user_id = %s{clause}
            """,
            (user_id,) + extra_params,
        )
        total, expense, income = cur.fetchone()

        total = safe_number(total)
        expense = abs(safe_number(expense))
        income = safe_number(income)
        savings_pct = (total / income * 100) if income > 0 else 0

        return {
            "total": total,
            "total_expense": expense,
            "total_income": income,
            "savings_percent": round(savings_pct, 1),
        }

    except Exception:
        logger.exception("Summary failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@app.get("/transactions", response_model=List[TransactionOut])
def get_transactions(
    response: Response,
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
    search: Optional[str] = None,
    category: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    limit: Annotated[Optional[int], Query(ge=1, le=1000)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    conn, cur = db

    try:
        if date_from and date_to and date_from > date_to:
            raise HTTPException(status_code=400, detail="Start date must be on or before end date")

        where = ["user_id = %s"]
        params = [user_id]
        if search and search.strip():
            where.append("description ILIKE %s")
            params.append(f"%{search.strip()}%")
        if category:
            where.append("category = %s")
            params.append(category)
        if date_from:
            where.append("date >= %s")
            params.append(date_from)
        if date_to:
            where.append("date <= %s")
            params.append(date_to)

        sql = (
            "SELECT id, date, description, amount, category, needs_categorization, "
            "categorization_source, normalized_merchant FROM transactions WHERE "
            + " AND ".join(where)
            + " ORDER BY date DESC, id DESC"
        )
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params.extend((limit + 1, offset))
        cur.execute(sql, tuple(params))
        rows = cur.fetchall()
        if limit is not None:
            has_more = len(rows) > limit
            rows = rows[:limit]
            response.headers["X-Has-More"] = "true" if has_more else "false"

        merchant_rule_names = {}
        if any(len(row) >= 7 and row[6] == "merchant_rule" for row in rows):
            cur.execute(
                "SELECT normalized_merchant, display_merchant FROM user_merchant_rules WHERE user_id = %s",
                (user_id,),
            )
            merchant_rule_names = {row[0]: row[1] for row in cur.fetchall()}

        result = []
        for row in rows:
            if len(row) >= 8:
                tx_id, tx_date, desc, amount, cat, needs_cat, source, norm_merchant = row[:8]
            elif len(row) >= 7:
                tx_id, tx_date, desc, amount, cat, needs_cat, source = row[:7]
                norm_merchant = None
            else:
                tx_id, needs_cat, source, norm_merchant = None, False, None, None
                tx_date, desc, amount, cat = row[:4]
            result.append(
                {
                    "id": tx_id,
                    "date": str(tx_date),
                    "description": desc,
                    "amount": amount,
                    "category": cat,
                    "needs_categorization": bool(needs_cat),
                    "categorization_explanation": build_transaction_categorization_explanation(
                        desc,
                        cat,
                        categorize,
                        categorization_source=source,
                        merchant_rule_name=merchant_rule_names.get(norm_merchant) if norm_merchant else None,
                    ),
                }
            )
        return result

    except HTTPException:
        raise

    except Exception:
        logger.exception("Transactions fetch failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@app.put("/transactions/{transaction_id}/category")
def update_transaction_category(
    transaction_id: int,
    request: CategoryUpdateRequest,
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    conn, cur = db
    category = (request.category or "").strip()
    if category not in SUPPORTED_CATEGORIES:
        raise HTTPException(status_code=422, detail="Choose a category from the supported list")

    try:
        cur.execute(
            "SELECT description, category, needs_categorization "
            "FROM transactions WHERE id = %s AND user_id = %s FOR UPDATE",
            (transaction_id, user_id),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Transaction was not found for this account")
        description, current_category, current_needs_cat = row[0], row[1], bool(row[2])
        normalized = normalize_merchant(description)
        display_name = safe_display_merchant(description)

        if request.remember_merchant and not normalized:
            raise HTTPException(
                status_code=422,
                detail="This description is too generic to remember as a merchant",
            )

        if request.apply_to_matching:
            if not normalized:
                raise HTTPException(
                    status_code=422,
                    detail="This description cannot be normalized reliably for matching transactions",
                )
            is_target_eligible = (
                current_needs_cat
                or current_category is None
                or not str(current_category).strip()
                or str(current_category).strip().lower() == "others"
            )
            if not is_target_eligible:
                raise HTTPException(
                    status_code=409,
                    detail="This transaction is already categorized and cannot be bulk-reassigned",
                )
            cur.execute(
                """
                SELECT id, description, normalized_merchant
                FROM transactions
                WHERE user_id = %s
                  AND (
                      needs_categorization IS TRUE
                      OR category IS NULL
                      OR btrim(category) = ''
                      OR lower(btrim(category)) = 'others'
                  )
                ORDER BY id
                FOR UPDATE
                """,
                (user_id,),
            )
            matching_ids = [
                candidate_id
                for candidate_id, candidate_desc, candidate_norm in cur.fetchall()
                if (candidate_norm == normalized or normalize_merchant(candidate_desc) == normalized)
            ]
            if transaction_id not in matching_ids:
                matching_ids.append(transaction_id)
            cur.execute(
                """
                UPDATE transactions
                SET category = %s,
                    needs_categorization = FALSE,
                    normalized_merchant = %s,
                    categorization_source = 'manual'
                WHERE user_id = %s
                  AND id = ANY(%s)
                  AND (
                      needs_categorization IS TRUE
                      OR category IS NULL
                      OR btrim(category) = ''
                      OR lower(btrim(category)) = 'others'
                  )
                RETURNING id
                """,
                (category, normalized, user_id, matching_ids),
            )
            updated_ids = [updated[0] for updated in cur.fetchall()]
            if transaction_id not in updated_ids:
                raise HTTPException(
                    status_code=409,
                    detail="This transaction no longer needs categorization",
                )
        else:
            cur.execute(
                """
                UPDATE transactions
                SET category = %s,
                    needs_categorization = FALSE,
                    normalized_merchant = %s,
                    categorization_source = 'manual'
                WHERE id = %s AND user_id = %s
                RETURNING id
                """,
                (category, normalized, transaction_id, user_id),
            )
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Transaction was not found for this account")
            updated_ids = [transaction_id]

        if request.remember_merchant:
            cur.execute(
                """
                INSERT INTO user_merchant_rules (user_id, normalized_merchant, display_merchant, category)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (user_id, normalized_merchant)
                DO UPDATE SET display_merchant = EXCLUDED.display_merchant,
                              category = EXCLUDED.category
                """,
                (user_id, normalized, display_name or normalized, category),
            )

        conn.commit()
        return {
            "status": "success",
            "transaction_id": transaction_id,
            "category": category,
            "needs_categorization": False,
            "categorization_source": "manual",
            "merchant_rule_saved": bool(request.remember_merchant),
            "transactions_updated": len(updated_ids),
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        logger.exception("Transaction category update failed for user %s", user_id)
        raise HTTPException(status_code=500, detail="Transaction category could not be updated")


@app.get("/merchant-rules", response_model=List[MerchantRuleOut])
def list_merchant_rules(user_id: int = Depends(get_current_user_id), db=Depends(get_db)):
    conn, cur = db
    try:
        cur.execute(
            """
            SELECT id, display_merchant, normalized_merchant, category
            FROM user_merchant_rules
            WHERE user_id = %s
            ORDER BY display_merchant, id
            """,
            (user_id,),
        )
        return [
            {
                "id": row[0],
                "merchant": row[1],
                "normalized_merchant": row[2],
                "category": row[3],
            }
            for row in cur.fetchall()
        ]
    except Exception:
        conn.rollback()
        logger.exception("Merchant rule listing failed for user %s", user_id)
        raise HTTPException(status_code=500, detail="Merchant rules could not be loaded")


@app.put("/merchant-rules/{rule_id}")
def update_merchant_rule(
    rule_id: int,
    request: MerchantRuleUpdateRequest,
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    category = (request.category or "").strip()
    if category not in SUPPORTED_CATEGORIES:
        raise HTTPException(status_code=422, detail="Choose a category from the supported list")
    conn, cur = db
    try:
        cur.execute(
            "UPDATE user_merchant_rules SET category = %s "
            "WHERE id = %s AND user_id = %s RETURNING id",
            (category, rule_id, user_id),
        )
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Merchant rule was not found for this account")
        conn.commit()
        return {"status": "success", "rule_id": rule_id, "category": category}
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        logger.exception("Merchant rule update failed for user %s", user_id)
        raise HTTPException(status_code=500, detail="Merchant rule could not be updated")


@app.delete("/merchant-rules/{rule_id}", response_model=StatusMessage)
def delete_merchant_rule(
    rule_id: int,
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    conn, cur = db
    try:
        cur.execute(
            "DELETE FROM user_merchant_rules WHERE id = %s AND user_id = %s RETURNING id",
            (rule_id, user_id),
        )
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Merchant rule was not found for this account")
        conn.commit()
        return {"message": "Merchant rule deleted"}
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        logger.exception("Merchant rule deletion failed for user %s", user_id)
        raise HTTPException(status_code=500, detail="Merchant rule could not be deleted")


@app.get("/category-breakdown", response_model=List[CategoryOut])
def category_breakdown(
    range: str = "all",
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    conn, cur = db
    start_date = get_date_filter(range)
    clause, extra_params = build_date_clause(start_date)

    try:
        cur.execute(
            f"""
            SELECT category, ABS(SUM(amount)) AS total
            FROM transactions
            WHERE user_id = %s AND amount < 0{clause}
            GROUP BY category
            ORDER BY total DESC
            """,
            (user_id,) + extra_params,
        )
        rows = cur.fetchall()

        return [{"category": row[0], "total": safe_number(row[1])} for row in rows]

    except Exception:
        logger.exception("Category breakdown failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@app.get("/monthly-trend", response_model=List[TrendOut])
def monthly_trend(
    range: str = "all",
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    conn, cur = db
    start_date = get_date_filter(range)
    clause, extra_params = build_date_clause(start_date)

    try:
        cur.execute(
            f"""
            SELECT TO_CHAR(DATE_TRUNC('month', date), 'Mon-YY') AS month,
                   SUM(amount) AS total
            FROM transactions
            WHERE user_id = %s{clause}
            GROUP BY DATE_TRUNC('month', date)
            ORDER BY DATE_TRUNC('month', date)
            """,
            (user_id,) + extra_params,
        )
        rows = cur.fetchall()

        return [{"month": row[0], "total": safe_number(row[1])} for row in rows]

    except Exception:
        logger.exception("Monthly trend failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@app.get("/insights", response_model=InsightResponse)
def get_insights(
    range: str = "all",
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    conn, cur = db
    start_date = get_date_filter(range)
    clause, extra_params = build_date_clause(start_date)
    params = (user_id,) + extra_params

    try:
        insights = []

        cur.execute(
            f"""
            SELECT COALESCE(SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END),0),
                   COALESCE(ABS(SUM(CASE WHEN amount < 0 THEN amount ELSE 0 END)),0)
            FROM transactions
            WHERE user_id = %s{clause}
            """,
            params,
        )
        income, expense = cur.fetchone()
        income = safe_number(income)
        expense = safe_number(expense)

        if income > 0:
            savings = income - expense
            ratio = (savings / income) * 100

            if savings >= 0:
                insights.append(
                    f"You saved {savings:,.0f} amount units this period ({ratio:.1f}% of income)"
                )
            else:
                insights.append(f"Warning: Overspent by {abs(savings):,.0f} amount units")

            spend_ratio = (expense / income) * 100
            if spend_ratio > 80:
                insights.append("Warning: You are spending more than 80% of income")

        cur.execute(
            f"""
            SELECT category, ABS(SUM(amount)) AS total
            FROM transactions
            WHERE user_id = %s{clause} AND amount < 0
            GROUP BY category
            ORDER BY total DESC
            LIMIT 1
            """,
            params,
        )
        row = cur.fetchone()
        if row:
            insights.append(f"Highest expense category is {row[0]} ({row[1]:,.0f} amount units)")

        cur.execute(
            f"""
            SELECT description, ABS(SUM(amount)) AS total
            FROM transactions
            WHERE user_id = %s{clause} AND amount < 0
            GROUP BY description
            ORDER BY total DESC
            LIMIT 3
            """,
            params,
        )
        rows = cur.fetchall()
        if rows:
            names = [row[0] for row in rows]
            insights.append(f"Top spending merchants: {', '.join(names)}")

        cur.execute(
            f"""
            SELECT description, ABS(amount)
            FROM transactions
            WHERE user_id = %s{clause} AND amount < 0
            ORDER BY ABS(amount) DESC
            LIMIT 1
            """,
            params,
        )
        row = cur.fetchone()
        if row:
            insights.append(f"Largest single expense: {row[0]} ({row[1]:,.0f} amount units)")

        cur.execute(
            f"""
            SELECT COALESCE(ABS(SUM(amount)),0)
            FROM transactions
            WHERE user_id = %s{clause}
            AND amount < 0
            AND EXTRACT(DOW FROM date) IN (0,6)
            """,
            params,
        )
        row = cur.fetchone()
        weekend = safe_number(row[0]) if row else 0

        if expense > 0:
            pct = (weekend / expense) * 100
            if pct > 35:
                insights.append(f"Weekend spending is high ({pct:.1f}% of expenses)")

        cur.execute(
            f"""
            SELECT AVG(month_total)
            FROM (
                SELECT ABS(SUM(amount)) AS month_total
                FROM transactions
                WHERE user_id = %s{clause}
                AND amount < 0
                GROUP BY DATE_TRUNC('month', date)
            ) t
            """,
            params,
        )
        row = cur.fetchone()
        avg_month = safe_number(row[0]) if row else 0

        if avg_month > 0:
            insights.append(f"Average monthly spend: {avg_month:,.0f} amount units")

        if not insights:
            insights.append("No insights available for selected period")

        return {"insights": insights}

    except Exception:
        logger.exception("Insights generation failed")
        raise HTTPException(status_code=500, detail="Internal server error")


def _date_value(value):
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date) else None


def build_dashboard_overview(
    rows,
    range_value="all",
    *,
    coverage_intervals=None,
    account_currency=None,
):
    """Build existing dashboard sections from user-scoped transactions and coverage."""
    confirmed_currency = account_currency if account_currency == "INR" else None
    amount_unit = "INR" if confirmed_currency == "INR" else "amount units"
    start_date = get_date_filter(range_value)
    filtered_rows = []
    for row in rows:
        row_date = _date_value(row[0])
        if start_date is None or (row_date is not None and row_date >= start_date):
            filtered_rows.append(row)

    coverage = summarize_statement_coverage(
        coverage_intervals,
        [row[0] for row in rows],
    )
    month_status_map = {item["month"]: item["status"] for item in coverage["months"]}
    complete_month_set = set(coverage["complete_months"])

    total = sum(safe_number(row[2]) for row in filtered_rows)
    total_expense = sum(abs(safe_number(row[2])) for row in filtered_rows if row[2] is not None and row[2] < 0)
    total_income = sum(safe_number(row[2]) for row in filtered_rows if row[2] is not None and row[2] > 0)
    summary = {
        "total": total,
        "total_expense": total_expense,
        "total_income": total_income,
        "savings_percent": round(total / total_income * 100, 1) if total_income > 0 else 0,
    }

    category_totals = defaultdict(float)
    monthly_totals = defaultdict(float)
    monthly_income = defaultdict(float)
    monthly_expenses = defaultdict(float)
    description_totals = defaultdict(float)
    weekend_expense = 0.0
    for row in filtered_rows:
        row_date, description, raw_amount, category = row[:4]
        amount = safe_number(raw_amount)
        row_date = _date_value(row_date)
        if row_date is not None:
            monthly_totals[(row_date.year, row_date.month)] += amount
            if amount > 0:
                monthly_income[(row_date.year, row_date.month)] += amount
        if amount >= 0:
            continue
        expense = abs(amount)
        category_totals[category] += expense
        description_totals[description] += expense
        if row_date is not None:
            monthly_expenses[(row_date.year, row_date.month)] += expense
            if row_date.weekday() in (5, 6):
                weekend_expense += expense

    categories = [
        {"category": category, "total": amount}
        for category, amount in sorted(category_totals.items(), key=lambda item: item[1], reverse=True)
    ]
    trend = [
        {
            "month": date(year, month, 1).strftime("%b-%y"),
            "total": amount,
            "income": monthly_income[(year, month)],
            "expenses": monthly_expenses[(year, month)],
            "coverage_status": month_status_map.get(f"{year:04d}-{month:02d}", "uncovered"),
        }
        for (year, month), amount in sorted(monthly_totals.items())
    ]

    insights = []
    if total_income > 0:
        savings = total_income - total_expense
        ratio = savings / total_income * 100
        if savings >= 0:
            insights.append(f"You saved {savings:,.0f} {amount_unit} this period ({ratio:.1f}% of income)")
        else:
            insights.append(f"Warning: Overspent by {abs(savings):,.0f} {amount_unit}")
        if total_expense / total_income * 100 > 80:
            insights.append("Warning: You are spending more than 80% of income")

    if category_totals:
        category, amount = max(category_totals.items(), key=lambda item: item[1])
        insights.append(f"Highest expense category is {category} ({amount:,.0f} {amount_unit})")
    if description_totals:
        top_descriptions = sorted(description_totals.items(), key=lambda item: item[1], reverse=True)[:3]
        insights.append(f"Top spending merchants: {', '.join(str(item[0]) for item in top_descriptions)}")

    largest = max(
        (row for row in filtered_rows if row[2] is not None and row[2] < 0),
        key=lambda row: abs(row[2]),
        default=None,
    )
    if largest:
        insights.append(f"Largest single expense: {largest[1]} ({abs(largest[2]):,.0f} {amount_unit})")
    if total_expense > 0 and weekend_expense / total_expense * 100 > 35:
        insights.append(f"Weekend spending is high ({weekend_expense / total_expense * 100:.1f}% of expenses)")
    complete_period_expenses = []
    for month_label in sorted(complete_month_set):
        year, month = map(int, month_label.split("-"))
        if start_date is not None and date(year, month, 1) < start_date:
            continue
        complete_period_expenses.append(monthly_expenses.get((year, month), 0.0))
    if complete_period_expenses:
        average_month = sum(complete_period_expenses) / len(complete_period_expenses)
        if average_month > 0:
            month_count = len(complete_period_expenses)
            month_label_word = "month" if month_count == 1 else "months"
            insights.append(
                f"Average monthly spend ({month_count} complete covered {month_label_word}, "
                f"incl. confirmed zero-transaction months): {average_month:,.0f} {amount_unit}"
            )
    elif monthly_expenses:
        insights.append(
            "Statement coverage is incomplete; confirm statement periods before relying on monthly averages."
        )
    if not insights:
        insights.append("No insights available for selected period")

    transaction_rows = [
        {
            "date": str(row[0]),
            "description": row[1],
            "amount": safe_number(row[2]),
            "category": row[3],
        }
        for row in rows
    ]
    forecast = monthly_spending_forecast(
        [(row[0], row[2]) for row in rows if row[2] is not None and row[2] < 0],
        coverage_intervals=coverage_intervals,
    )
    if confirmed_currency == "INR":
        forecast["currency"] = "Confirmed account currency: INR. No conversion is performed."
    anomalies = detect_unusual_spending(
        [(row[0], row[1], row[3], row[2]) for row in rows if row[2] is not None and row[2] < 0]
    )
    return {
        "summary": summary,
        "categories": categories,
        "trend": trend,
        "insights": {"insights": insights},
        "transactions": transaction_rows[:10],
        "transactions_total": len(transaction_rows),
        "available_categories": list(SUPPORTED_CATEGORIES),
        "needs_categorization_count": sum(
            bool(row[5]) for row in filtered_rows if len(row) >= 6
        ),
        "account_currency": confirmed_currency,
        "coverage": coverage,
        "forecast": forecast,
        "anomalies": anomalies,
    }


@app.get("/dashboard-overview", response_model=DashboardOverviewOut)
def dashboard_overview(
    range: str = "all",
    user_id: int = Depends(get_current_user_id),
    db=Depends(get_db),
):
    _conn, cur = db
    try:
        cur.execute(
            """
            SELECT date, description, amount, category, id, needs_categorization
            FROM transactions
            WHERE user_id = %s
            ORDER BY date DESC, id DESC
            """,
            (user_id,),
        )
        rows = cur.fetchall()
        cur.execute(
            """
            SELECT period_start, period_end
            FROM user_statement_coverage
            WHERE user_id = %s
            ORDER BY period_start, period_end
            """,
            (user_id,),
        )
        coverage_rows = cur.fetchall()
        cur.execute(
            "SELECT account_currency FROM users WHERE id = %s",
            (user_id,),
        )
        currency_row = cur.fetchone()
        account_currency = currency_row[0] if currency_row else None
        return build_dashboard_overview(
            rows,
            range,
            coverage_intervals=coverage_rows,
            account_currency=account_currency,
        )
    except Exception:
        logger.exception("Dashboard overview failed")
        raise HTTPException(status_code=500, detail="Dashboard overview could not be loaded")


@app.get("/forecast")
def expense_forecast(user_id: int = Depends(get_current_user_id), db=Depends(get_db)):
    conn, cur = db
    try:
        cur.execute("SELECT date, amount FROM transactions WHERE user_id = %s AND amount < 0 ORDER BY date", (user_id,))
        tx_rows = cur.fetchall()
        cur.execute(
            """
            SELECT period_start, period_end
            FROM user_statement_coverage
            WHERE user_id = %s
            ORDER BY period_start, period_end
            """,
            (user_id,),
        )
        coverage_rows = cur.fetchall()
        return monthly_spending_forecast(tx_rows, coverage_intervals=coverage_rows)
    except Exception:
        logger.exception("Forecast calculation failed")
        raise HTTPException(status_code=500, detail="Forecast could not be calculated")


@app.get("/anomalies")
def unusual_spending(user_id: int = Depends(get_current_user_id), db=Depends(get_db)):
    conn, cur = db
    try:
        cur.execute("SELECT date, description, category, amount FROM transactions WHERE user_id = %s AND amount < 0 ORDER BY date", (user_id,))
        return detect_unusual_spending(cur.fetchall())
    except Exception:
        logger.exception("Anomaly analysis failed")
        raise HTTPException(status_code=500, detail="Unusual spending analysis could not be calculated")

