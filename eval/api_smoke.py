"""Prueba de humo de la API con servidor y consultas reales. Gasta crédito del LLM."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import httpx

from leyes_pe.api.auth import COOKIE_NAME
from leyes_pe.config import Config

BASE = "http://127.0.0.1:8000"
SET_PATH = ROOT / "eval" / "golden.toml"
DIST = ROOT / "web" / "dist"

SMOKE_EMAIL = "humo@leyes-pe.local"

DEPOSIT_USD = "1"

TOP_UP_THRESHOLD_MICROS = 50_000

GOLDEN_QUERY_ID = 1

FOLLOW_UP_QUERY = "¿y a quién le toca probar que no hubo culpa?"

MAXIMUM_WAIT_SEC = 900.0
POLLING_INTERVAL_SEC = 2.0
SHUTDOWN_WAIT_SEC = 20.0

STAGES_ORDER = (
    "reformulando",
    "clasificando",
    "expandiendo",
    "recuperando",
    "redactando",
    "verificando",
)

FINAL = ("answer", "no_answer", "repealed")


class SmokeFailed(Exception):
    pass


def _block_event(block: str) -> tuple[str, dict[str, Any]] | None:
    name = ""
    data = ""
    for line in block.split("\n"):
        if line.startswith("event:"):
            name = line[len("event:") :].strip()
        elif line.startswith("data:"):
            data += line[len("data:") :].strip()
    if not name or not data:
        return None
    return name, json.loads(data)


def _operator_cookie() -> str:
    process = subprocess.run(
        [sys.executable, "-m", "leyes_pe.cli", "sesion-local", "--email", SMOKE_EMAIL],
        cwd=ROOT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if process.returncode != 0:
        raise SmokeFailed(
            f"`leyes sesion-local` salió con código {process.returncode}. Sin sesión no hay "
            f"humo: desde el portero las siete rutas de la API piden cookie. "
            f"Lo que dijo: {process.stderr.strip()[:400] or '(nada por stderr)'}"
        )
    prefix = f"{COOKIE_NAME}="
    for line in process.stdout.splitlines():
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    raise SmokeFailed(
        f"`leyes sesion-local` no escribió ninguna línea que empiece por {prefix!r}. "
        f"Escribió {len(process.stdout.splitlines())} líneas, y no se reproducen aquí "
        f"porque una de ellas podría llevar el token dentro."
    )


def _credit(amount_usd: str) -> str:
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "leyes_pe.cli",
            "deposito",
            "--email",
            SMOKE_EMAIL,
            "--monto-usd",
            amount_usd,
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if process.returncode != 0:
        raise SmokeFailed(
            f"`leyes deposito` salió con código {process.returncode}. Sin saldo no hay humo: "
            f"desde el saldo la consulta contesta 402 antes de gastar un token. "
            f"Lo que dijo: {(process.stdout + process.stderr).strip()[:400] or '(nada)'}"
        )
    return process.stdout.strip()


def _start_server(record: Path) -> subprocess.Popen[bytes]:
    environment = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    with record.open("wb") as output:
        return subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "leyes_pe.api.app:real_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
                "--log-level",
                "info",
            ],
            cwd=ROOT,
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
        )


def _wait_readiness(process: subprocess.Popen[bytes], record: Path, token: str) -> float:
    started = time.monotonic()
    cookie = {COOKIE_NAME: token}
    while time.monotonic() - started < MAXIMUM_WAIT_SEC:
        if process.poll() is not None:
            raise SmokeFailed(
                f"El servidor murió al arrancar (código {process.returncode}). "
                f"El log está en {record} y no se vuelca aquí: puede llevar la clave."
            )
        try:
            answer = httpx.get(f"{BASE}/auth/me", cookies=cookie, timeout=10.0)
            if answer.status_code == 200 and answer.json().get("email") == SMOKE_EMAIL:
                return time.monotonic() - started
            if answer.status_code == 401:
                raise SmokeFailed(
                    "El servidor contesta 401 en /auth/me: es el nuestro --ese código en esa "
                    "ruta solo lo da este portero-- y la sesión de operador no le vale. "
                    "Mira que `leyes sesion-local` y el servidor lean el MISMO "
                    "`DATABASE_URL` del `.env`."
                )
        except httpx.TransportError:
            pass
        time.sleep(POLLING_INTERVAL_SEC)
    raise SmokeFailed(
        f"En {MAXIMUM_WAIT_SEC:.0f} s nadie contestó en {BASE} como contesta esta API, "
        f"y el proceso del servidor sigue vivo. O BGE-M3 tarda más que eso --arranque en "
        f"frío, descargando 2,2 GB-- o quien tiene el puerto es otro programa. "
        f"El log está en {record}."
    )


def _switch_off(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=SHUTDOWN_WAIT_SEC)
        return
    except subprocess.TimeoutExpired:
        print(f"  el servidor no terminó en {SHUTDOWN_WAIT_SEC:.0f} s; se mata")
    process.kill()
    process.wait(timeout=SHUTDOWN_WAIT_SEC)


def _delete_the_log(record: Path) -> bool:
    for wait_time in (0.0, 0.5, 1.0, 2.0):
        if wait_time:
            time.sleep(wait_time)
        try:
            record.unlink(missing_ok=True)
            return True
        except PermissionError:
            continue
    return False


def _startup_line(record: Path, prefix: str) -> str | None:
    text = record.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        if prefix in line:
            return line.strip()
    return None


def _golden_set_query(identifier: int) -> str:
    question_set = tomllib.loads(SET_PATH.read_text(encoding="utf-8"))
    for query in question_set["query"]:
        if query["id"] == identifier:
            if query["mode"] != "cita_exacta":
                raise SmokeFailed(
                    f"La consulta {identifier} del dorado ya no es cita_exacta "
                    f"(es {query['mode']}); elige otra."
                )
            return query["query"]
    raise SmokeFailed(f"No hay consulta con id {identifier} en {SET_PATH}.")


def _drain(
    client: httpx.Client, conversation: int, question: str, query_id: str
) -> list[tuple[str, dict, float]]:
    events: list[tuple[str, dict, float]] = []
    body = {"question": question, "query_id": query_id}
    started = time.monotonic()
    with client.stream(
        "POST",
        f"/conversations/{conversation}/query",
        json=body,
        headers={"accept": "text/event-stream"},
        timeout=httpx.Timeout(120.0),
    ) as answer:
        if answer.status_code != 200:
            answer.read()
            raise SmokeFailed(f"El consultar respondió {answer.status_code}.")
        returned = answer.headers.get("x-query-id")
        if returned != query_id:
            answer.read()
            raise SmokeFailed(
                f"El servidor se quedó con otro id de consulta: {returned!r} "
                f"en vez de {query_id!r}."
            )
        rest = ""
        for chunk in answer.iter_text():
            rest += chunk
            blocks = rest.split("\n\n")
            rest = blocks.pop()
            for block in blocks:
                pair = _block_event(block)
                if pair is None:
                    continue
                events.append((pair[0], pair[1], (time.monotonic() - started) * 1000))
    return events


def _check_the_order(events: list[tuple[str, dict, float]]) -> None:
    names = [name for name, _, _ in events]

    if "error" in names:
        reason = next(p for n, p, _ in events if n == "error")["reason"]
        raise SmokeFailed(f"El stream trajo un error: {reason}")

    if "articles" not in names:
        raise SmokeFailed("No llegó el evento `articulos`.")

    final = [n for n in names if n in FINAL]
    if len(final) != 1:
        raise SmokeFailed(f"Se esperaba UN final y llegaron {len(final)}: {final}")
    if names[-1] not in FINAL:
        raise SmokeFailed(f"El último evento no es un final, es `{names[-1]}`.")
    if names.index("articles") > names.index(final[0]):
        raise SmokeFailed("`articles` llegó DESPUÉS del final, y tiene que llegar antes.")

    seen: list[str] = []
    for name, payload, _ in events:
        if name == "stage" and payload["stage"] not in seen:
            seen.append(payload["stage"])
    expected = [e for e in STAGES_ORDER if e in seen]
    if seen != expected:
        raise SmokeFailed(f"Las etapas llegaron desordenadas: {seen} (se esperaba {expected})")


def _check_neighbors(events: list[tuple[str, dict, float]]) -> None:
    payload = next(p for n, p, _ in events if n == "articles")
    if "neighbors" in payload:
        raise SmokeFailed(
            "El evento `articulos` trae `colindantes`. En la v1 va AUSENTE: "
            "una lista vacía diría «se miró y no hay»."
        )


def _check_static_files(client: httpx.Client) -> list[str]:
    if not DIST.is_dir():
        raise SmokeFailed(f"No existe {DIST}: falta `cd web && npm run build`.")

    bodies: dict[str, str] = {}
    for route in ("/", "/?api=1"):
        answer = client.get(route)
        if answer.status_code != 200:
            raise SmokeFailed(f"{route} respondió {answer.status_code}, no 200.")
        if 'id="raiz"' not in answer.text:
            raise SmokeFailed(f"{route} devolvió 200 pero el cuerpo no es el index de la UI.")
        bodies[route] = answer.text

    checked = list(bodies)
    actives = sorted(set(re.findall(r'(?:src|href)="(/assets/[^"]+)"', bodies["/"])))
    if not actives:
        raise SmokeFailed("El index servido no referencia ningún `/assets/...`.")
    for active in actives:
        answer = client.get(active)
        if answer.status_code != 200:
            raise SmokeFailed(f"{active} respondió {answer.status_code}, no 200.")
        checked.append(active)
    return checked


def _check_the_gatekeeper(conversation: int) -> list[str]:
    checked = []
    with httpx.Client(base_url=BASE, timeout=30.0) as foreign_one:
        for route in ("/auth/me", "/conversations", f"/conversations/{conversation}"):
            answer = foreign_one.get(route)
            if answer.status_code != 401:
                raise SmokeFailed(
                    f"Sin cookie, {route} contestó {answer.status_code} y tenía que ser 401. "
                    f"La API entera exige una sesión."
                )
            checked.append(route)
        index = foreign_one.get("/")
        if index.status_code != 200:
            raise SmokeFailed(
                f"Sin cookie, `/` contestó {index.status_code}: la SPA tiene que cargar "
                f"para poder enseñar la pantalla de acceso."
            )
    return checked


def _mow_the_conversation(client: httpx.Client, conversation: int) -> bool:
    try:
        answer = client.delete(f"/conversations/{conversation}")
    except httpx.HTTPError:
        return False
    return answer.status_code == 204


def _check_the_turn(client: httpx.Client, conversation: int, expected_ones: int) -> dict[str, Any]:
    answer = client.get(f"/conversations/{conversation}")
    if answer.status_code != 200:
        raise SmokeFailed(f"Releer la conversación respondió {answer.status_code}.")
    turns = answer.json()["turns"]
    if len(turns) != expected_ones:
        raise SmokeFailed(f"Se esperaban {expected_ones} turnos guardados y hay {len(turns)}.")
    return turns[-1]


def _check_the_rewritten(events: list[tuple[str, dict, float]], raw_row: str) -> str:
    rewritings = [p for n, p, _ in events if n == "stage" and p.get("stage") == "reformulando"]
    if not rewritings:
        stages = [p["stage"] for n, p, _ in events if n == "stage"]
        raise SmokeFailed(
            "La segunda consulta no trajo `etapa reformulando`: el servidor no vio el "
            f"turno anterior. Las etapas que llegaron: {stages}"
        )
    rewritten = rewritings[0].get("question", "")
    if not rewritten.strip():
        raise SmokeFailed("`reformulando` llegó con `pregunta` vacía.")
    if rewritten.strip() == raw_row.strip():
        raise SmokeFailed(
            f"La reformulada es idéntica a la cruda ({raw_row!r}): o no se reformuló, "
            f"o el juez se cayó y devolvió la original."
        )
    return rewritten


def _check_the_list(client: httpx.Client, conversation: int, label: str) -> dict[str, Any]:
    answer = client.get("/conversations")
    if answer.status_code != 200:
        raise SmokeFailed(f"Listar las conversaciones respondió {answer.status_code}.")
    rows = answer.json()
    row = next((f for f in rows if f["id"] == conversation), None)
    if row is None:
        raise SmokeFailed(
            f"La conversación {conversation} no sale en `GET /conversations` "
            f"({len(rows)} filas listadas)."
        )
    if row["turns"] != 2:
        raise SmokeFailed(f"La lista dice `turnos: {row['turns']}` y son 2.")
    if row["label"] != label:
        raise SmokeFailed(
            f"La etiqueta es {row['label']!r} y tenía que ser la PRIMERA pregunta, {label!r}."
        )
    return row


def _read_the_account(client: httpx.Client) -> dict[str, Any]:
    answer = client.get("/account")
    if answer.status_code != 200:
        raise SmokeFailed(f"`GET /account` respondió {answer.status_code}, no 200.")
    account = answer.json()
    missing = [
        key for key in ("balance_micros", "balance_text", "transactions") if key not in account
    ]
    if missing:
        raise SmokeFailed(f"`GET /account` no trae {missing}.")
    return account


def _credit_if_needed(account: dict[str, Any]) -> str | None:
    if account["balance_micros"] >= TOP_UP_THRESHOLD_MICROS:
        return None
    return _credit(DEPOSIT_USD)


def _check_the_billing(
    before: dict[str, Any], after: dict[str, Any], modes: tuple[str, str]
) -> list[dict[str, Any]]:
    transaction_entries = after["transactions"]
    if len(transaction_entries) < 2:
        raise SmokeFailed(
            f"Tras dos consultas, `GET /account` enseña {len(transaction_entries)} movimiento(s). "
            f"Tenían que estar por lo menos los dos cargos."
        )
    new = list(reversed(transaction_entries[:2]))

    for number, (ledger_entry, mode) in enumerate(zip(new, modes, strict=True), start=1):
        if ledger_entry["kind"] != "cargo":
            raise SmokeFailed(
                f"En el sitio del asiento de la consulta {number} hay un "
                f"{ledger_entry['kind']!r} y tenía que ser un cargo."
            )
        if ledger_entry["amount_micros"] >= 0:
            raise SmokeFailed(
                f"El cargo de la consulta {number} vale {ledger_entry['amount_micros']} micros: "
                f"un cargo es NEGATIVO en el libro (`sesiones.cargar` pone el signo)."
            )
        query = ledger_entry["query"]
        if query is None:
            raise SmokeFailed(
                f"El cargo de la consulta {number} no trae su recibo enlazado. La base lo "
                f"exige (`ck_movimiento_recibo_solo_en_cargos`) y la ruta lo une por fuera."
            )
        if query["mode"] != mode:
            raise SmokeFailed(
                f"El recibo del cargo {number} dice modo {query['mode']!r} y el stream de "
                f"esa consulta anunció {mode!r}: el cargo no apunta a SU recibo."
            )
        if query["input_tokens"] <= 0 or query["output_tokens"] <= 0:
            raise SmokeFailed(
                f"El recibo del cargo {number} dice {query['input_tokens']}/"
                f"{query['output_tokens']} tokens. Un cobro sobre cero tokens no se explica."
            )

    charged = sum(ledger_entry["amount_micros"] for ledger_entry in new)
    moved = after["balance_micros"] - before["balance_micros"]
    if moved != charged:
        raise SmokeFailed(
            f"El saldo se movió {moved} micros y los dos asientos suman {charged}. "
            f"La diferencia son {moved - charged} micros que el libro no explica: "
            f"o se cobró algo que no dejó asiento, o entró un movimiento de otro sitio."
        )
    return new


def _caption_label(name: str, payload: dict[str, Any]) -> str:
    if name == "stage":
        stage = payload["stage"]
        if stage == "verificando":
            return f"etapa verificando {payload['done']}/{payload['total']}"
        if stage == "expandiendo":
            return f"etapa expandiendo ({len(payload['terms'])} términos)"
        return f"etapa {stage}"
    if name == "articles":
        return f"ARTICULOS ({len(payload['articles'])}, modo {payload['mode']})"
    if name == "answer":
        return f"respuesta ({len(payload['citations'])} citas, {len(payload['failed'])} fallidas)"
    if name == "no_answer":
        return f"no_answer ({payload['reason']})"
    return name


def _run() -> int:
    config = Config()
    if not config.openai_api_key.strip():
        print("HUMO NO EJECUTADO: falta `OPENAI_API_KEY`.")
        print()
        print("  Este arnés corre el motor de verdad --dos consultas, del orden de")
        print("  0,004 $ en el proveedor y ~5.000 micros cargados a la cuenta del")
        print("  humo-- y sin clave no hay redactor ni juez. Ponla en `.env` o en")
        print("  el entorno y vuelve a lanzarlo.")
        print()
        print("  NO se ha arrancado el servidor y NO hay ninguna cifra que leer:")
        print("  un cero aquí sería indistinguible de una latencia de cero.")
        return 2

    question = _golden_set_query(GOLDEN_QUERY_ID)
    descriptor, log_path = tempfile.mkstemp(prefix="humo_api_", suffix=".log")
    os.close(descriptor)
    record = Path(log_path)

    print("HUMO DE LA API -- servidor real, motor real, dos consultas encadenadas")
    print("=" * 78)
    print(f"  consulta {GOLDEN_QUERY_ID} del dorado: {question!r}")
    print(f"  seguimiento (fijo aquí)   : {FOLLOW_UP_QUERY!r}")
    print(f"  log del servidor: {record}")
    print()

    token = _operator_cookie()
    print(f"  sesión de operador para {SMOKE_EMAIL} (la cookie NO se imprime)")
    print()

    process = _start_server(record)
    code = 1
    try:
        print("  arrancando (BGE-M3 son 2,2 GB; esto tarda minutos)...")
        lateness = _wait_readiness(process, record, token)
        print(f"  la API contesta /auth/me con la sesión puesta, en {lateness:.1f} s")
        for prefix in ("BGE-M3", "redactor="):
            line = _startup_line(record, prefix)
            if line:
                print(f"    {line}")
        print()

        with httpx.Client(base_url=BASE, timeout=30.0, cookies={COOKIE_NAME: token}) as client:
            static_files = _check_static_files(client)
            print(f"  estáticos: {len(static_files)} rutas a 200 -- {', '.join(static_files)}")

            initial_account = _read_the_account(client)
            top_up = _credit_if_needed(initial_account)
            if top_up is None:
                print(
                    f"  saldo antes: {initial_account['balance_text']} "
                    f"({initial_account['balance_micros']} micros) -- por encima del umbral "
                    f"de {TOP_UP_THRESHOLD_MICROS}, no se recarga"
                )
                account_before = initial_account
            else:
                print(
                    f"  saldo antes: {initial_account['balance_text']} "
                    f"({initial_account['balance_micros']} micros) -- por debajo del umbral "
                    f"de {TOP_UP_THRESHOLD_MICROS}, se recarga"
                )
                print(f"    {top_up}")
                account_before = _read_the_account(client)
            print()

            created = client.post("/conversations")
            if created.status_code != 201:
                raise SmokeFailed(f"Abrir conversación respondió {created.status_code}.")
            conversation = created.json()["id"]
            query_id = str(uuid.uuid4())
            print(f"  conversación {conversation} abierta · query_id {query_id}")

            closed = _check_the_gatekeeper(conversation)
            print(f"  sin cookie: 401 en {', '.join(closed)} · `/` sigue a 200")
            print()

            events = _drain(client, conversation, question, query_id)
            _check_the_order(events)
            _check_neighbors(events)
            turn = _check_the_turn(client, conversation, expected_ones=1)

            follow_up_id = str(uuid.uuid4())
            print(f"  repreguntando en la misma conversación · query_id {follow_up_id}")
            print()
            events_2 = _drain(client, conversation, FOLLOW_UP_QUERY, follow_up_id)
            _check_the_order(events_2)
            _check_neighbors(events_2)
            rewritten = _check_the_rewritten(events_2, FOLLOW_UP_QUERY)
            turn_2 = _check_the_turn(client, conversation, expected_ones=2)
            row = _check_the_list(client, conversation, label=question)

            modes = tuple(
                next(p for n, p, _ in sequence if n == "articles")["mode"]
                for sequence in (events, events_2)
            )
            account_after = _read_the_account(client)
            ledger_entries = _check_the_billing(account_before, account_after, modes)

            mowed = _mow_the_conversation(client, conversation)

        for return_label, sequence in (
            ("1.ª CONSULTA -- la del dorado", events),
            ("2.ª CONSULTA -- la repregunta", events_2),
        ):
            print(f"  LA LÍNEA DE TIEMPO DEL STREAM · {return_label}")
            for name, payload, ms in sequence:
                print(f"    {ms:8.0f} ms  {_caption_label(name, payload)}")
            print()

        print("  LAS CIFRAS")
        for number, sequence, saved in ((1, events, turn), (2, events_2, turn_2)):
            until_articles = next(ms for n, _, ms in sequence if n == "articles")
            print(f"    {number}.ª consulta")
            print(f"      latencia hasta `articulos` : {until_articles:.0f} ms")
            print(f"      total hasta el final       : {sequence[-1][2]:.0f} ms")
            print(f"      eventos en el stream       : {len(sequence)}")
            print(f"      turno guardado             : pregunta={saved['question']!r}")
            print(f"                                   reformulada={saved['rewritten_question']!r}")
            print(
                f"                                   respuesta="
                f"{'sí' if saved['answer'] else 'NULL'}"
            )
            print(
                f"                                   artículos="
                f"{len(saved['retrieved_articles'] or [])}"
            )
        print(f"    la reformulada del servidor  : {rewritten!r}")
        print(f"                     (la cruda)  : {FOLLOW_UP_QUERY!r}")
        print(
            f"    en `GET /conversations`     : id {row['id']}, {row['turns']} turnos, "
            f"etiqueta {row['label']!r}"
        )
        print(
            f"    conversación {conversation}                : "
            + ("segada (204); su telemetría se queda" if mowed else "SIGUE EN LA BASE")
        )
        print()

        print("  EL COBRO -- lo que costó, leído del libro por `GET /account`")
        for number, ledger_entry in enumerate(ledger_entries, start=1):
            query = ledger_entry["query"]
            print(
                f"    {number}.ª consulta  {ledger_entry['amount_text']}  "
                f"({ledger_entry['amount_micros']} micros) · recibo: modo {query['mode']}, "
                f"{query['input_tokens']}/{query['output_tokens']} tokens"
            )
        charged = sum(ledger_entry["amount_micros"] for ledger_entry in ledger_entries)
        moved = account_after["balance_micros"] - account_before["balance_micros"]
        print(
            f"    saldo   {account_before['balance_text']} -> {account_after['balance_text']}  "
            f"({account_before['balance_micros']} -> {account_after['balance_micros']} micros)"
        )
        print(
            f"    el saldo se movió {moved} micros · los dos asientos suman {charged} "
            f"-- CUADRA EXACTO"
        )
        print(f"    movimientos que enseña la cuenta: {len(account_after['transactions'])}")
        print()
        print("  HUMO VERDE: orden correcto en las dos vueltas, un final cada una,")
        print("  colindantes ausente, dos turnos guardados en la MISMA conversación,")
        print("  reformulada no vacía y distinta de la cruda, y la lista los cuenta.")
        print("  El flujo entero fue con sesión: sin ella, las tres rutas leídas")
        print("  contestan 401 y la SPA se sirve igual.")
        print("  Y las dos consultas se cobraron: el saldo bajó exactamente lo que")
        print("  dicen sus dos asientos, cada uno con SU recibo enlazado.")
        code = 0
        return code
    except SmokeFailed as failure:
        print()
        print(f"  HUMO ROJO: {failure}")
        return code
    finally:
        _switch_off(process)
        if code != 0 or not _delete_the_log(record):
            print(f"  el log del servidor sigue en {record}")


def main() -> int:
    return _run()


if __name__ == "__main__":
    raise SystemExit(main())
