"""Google Drive and Google Sheets helpers."""

import importlib
import io
import json
import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo


MEXICO_TZ = "America/Mexico_City"

# Google Sheets limits (grid cells across every tab of a spreadsheet, and
# columns per tab).  Only used to print a warning, never to block a write.
_SHEETS_MAX_CELLS = 10_000_000
_SHEETS_MAX_COLUMNS = 18_278


def _require_module(module_name, extra_name):
    try:
        return importlib.import_module(module_name)
    except ImportError as exc:
        raise ModuleNotFoundError(
            f"{module_name} is required for this feature. "
            f"Install it with `pip install \"automarket-utils[{extra_name}]\"`."
        ) from exc


def from_drive_to_local(drive, id_file, file_name):
    """Move a file from Google Drive to the current local directory."""
    links = drive.CreateFile({"id": id_file})
    links.GetContentFile(file_name)


def get_last_modification_date_drive(drive, sheet_id):
    id_ = sheet_id
    link = drive.CreateFile({"id": id_})
    timestamp_utc = link.GetRevisions()[-1].get("modifiedDate")
    dt_utc = datetime.fromisoformat(timestamp_utc.replace("Z", "+00:00"))
    dt_mexico_city = dt_utc.astimezone(ZoneInfo(MEXICO_TZ))
    return dt_mexico_city.strftime("%Y-%m-%d")


def create_sheets_in_drive_folder(gc, file_name, folder_id, df_to_set=None):
    spreadsheet = gc.create(file_name, folder_id=folder_id)
    worksheet = spreadsheet.sheet1
    if df_to_set is not None:
        gspread_dataframe = _require_module("gspread_dataframe", "drive")
        gspread_dataframe.set_with_dataframe(worksheet, df_to_set)
    print(f"Google Sheet {file_name} created and updated in folder ID: {folder_id}")


def create_folder_in_drive_folder(drive, folder_name, parent_folder_id):
    """Create a Google Drive folder inside a parent folder."""
    folder_metadata = {
        "title": folder_name,
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [{"id": parent_folder_id}],
    }

    try:
        folder = drive.CreateFile(folder_metadata)
        folder.Upload()
        print("Created folder ID:", folder["id"])
        return folder["id"]
    except Exception as e:
        print(f"Failed to create folder {folder_name!r}: {e}")
        raise


def update_sheets_in_drive_folder(
    gc,
    spreadsheet_id,
    worksheet_name,
    df_to_update,
    reset_number_formats: bool = True,
    retries: int = 3,
    initial_delay: float = 2.0,
    backoff_factor: float = 2.0,
):
    """Update a worksheet with a DataFrame, retrying on failure.

    By default, existing number formats are reset before writing.  This avoids
    stale date, currency, or percentage formats changing how replacement data
    is displayed, while preserving other worksheet formatting and settings.
    """
    gspread_dataframe = _require_module("gspread_dataframe", "drive")

    attempt = 0
    delay = initial_delay
    while attempt < retries:
        attempt += 1
        spreadsheet_title = spreadsheet_id
        try:
            spreadsheet = gc.open_by_key(spreadsheet_id)
            spreadsheet_title = spreadsheet.title
            worksheet = spreadsheet.worksheet(worksheet_name)
            worksheet.clear()
            if reset_number_formats:
                spreadsheet.batch_update(
                    {
                        "requests": [
                            {
                                "repeatCell": {
                                    "range": {"sheetId": worksheet.id},
                                    "cell": {
                                        "userEnteredFormat": {"numberFormat": {}}
                                    },
                                    "fields": "userEnteredFormat.numberFormat",
                                }
                            }
                        ]
                    }
                )
            gspread_dataframe.set_with_dataframe(worksheet, df_to_update)

            print(
                f"[attempt {attempt}/{retries}] "
                f"Google Sheet {spreadsheet_title!r} - {worksheet_name!r} "
                f"updated with new data."
            )
            return
        except Exception as e:
            print(
                f"[attempt {attempt}/{retries}] "
                f"Failed to update sheet {spreadsheet_title!r} - {worksheet_name!r}: {e}"
            )

            if attempt >= retries:
                print("Exhausted all retries; giving up.")
                raise

            print(f"Retrying in {delay} seconds...")
            time.sleep(delay)
            delay *= backoff_factor


def read_from_google_sheets(
    gc,
    spreadsheet_id,
    sheetname=None,
    retries: int = 3,
    initial_delay: float = 2.0,
    backoff_factor: float = 2.0,
):
    """Read a Google Sheets worksheet into a DataFrame, retrying on failure."""
    gspread_dataframe = _require_module("gspread_dataframe", "drive")

    attempt = 0
    delay = initial_delay
    while attempt < retries:
        attempt += 1
        spreadsheet_title = spreadsheet_id
        try:
            spreadsheet = gc.open_by_key(spreadsheet_id)
            spreadsheet_title = spreadsheet.title
            if sheetname is None:
                worksheet = spreadsheet.sheet1
            else:
                worksheet = spreadsheet.worksheet(sheetname)
            df = gspread_dataframe.get_as_dataframe(
                worksheet,
                evaluate_formulas=True,
                value_render_option="UNFORMATTED_VALUE",
            )
            print(
                f"[attempt {attempt}/{retries}] "
                f"Google Sheet {spreadsheet_title!r} - {sheetname or 'sheet1'!r} "
                f"read successfully."
            )
            return df
        except Exception as e:
            print(
                f"[attempt {attempt}/{retries}] "
                f"Failed to read sheet {spreadsheet_title!r} - {sheetname or 'sheet1'!r}: {e}"
            )
            if attempt >= retries:
                print("Exhausted all retries; giving up.")
                raise
            print(f"Retrying in {delay} seconds...")
            time.sleep(delay)
            delay *= backoff_factor


def list_file_ids_for_drive_folder(drive, folder_id: str):
    file_list = drive.ListFile({"q": f"'{folder_id}' in parents and trashed=false"}).GetList()
    file_id_dict = {}
    for file in file_list:
        file_id_dict[file["title"]] = file["id"]
    return file_id_dict


def list_sheets_ids_for_drive_folder(drive, folder_id: str) -> dict:
    """Recursively list all Google Sheets in a Drive folder and its subfolders.

    Walks the entire folder tree rooted at ``folder_id`` and collects every
    file whose MIME type is ``application/vnd.google-apps.spreadsheet``.
    Sub-folders are traversed automatically at any depth.

    Parameters
    ----------
    drive : GoogleDrive
        Authenticated PyDrive2 client.
    folder_id : str
        Drive ID of the root folder to search.

    Returns
    -------
    dict
        ``{sheet_title: sheet_drive_id}`` for every Sheets file found.
        When two files share the same title the duplicate entry is keyed as
        ``"<title> (<drive_id>)"`` to prevent collisions.
    """
    SHEETS_MIME = "application/vnd.google-apps.spreadsheet"
    FOLDER_MIME = "application/vnd.google-apps.folder"

    result: dict = {}

    def _walk(fid: str) -> None:
        items = drive.ListFile(
            {"q": f"'{fid}' in parents and trashed=false"}
        ).GetList()
        for item in items:
            mime = item.get("mimeType", "")
            if mime == SHEETS_MIME:
                title = item["title"]
                if title in result:
                    title = f"{title} ({item['id']})"
                result[title] = item["id"]
            elif mime == FOLDER_MIME:
                _walk(item["id"])

    _walk(folder_id)
    return result


def read_csv_from_drive(drive, file_id):
    pd = importlib.import_module("pandas")
    file = drive.CreateFile({"id": file_id})
    csv_bytes = file.GetContentString()
    return pd.read_csv(io.StringIO(csv_bytes))


def write_csv_to_drive(drive, file_id, df):
    """Overwrite an existing CSV in Drive using its file ID."""
    csv_buffer = io.StringIO()
    df.to_csv(csv_buffer, index=False)
    csv_buffer.seek(0)

    file = drive.CreateFile({"id": file_id})
    file.SetContentString(csv_buffer.getvalue())
    file.Upload()

    print("Updated successfully.")


def create_csv_file_in_drive_folder(drive, folder_id, df, filename):
    """Create a CSV file in a Drive folder."""
    csv_buffer = io.StringIO()
    df.to_csv(csv_buffer, index=False)
    csv_buffer.seek(0)
    csv_str = csv_buffer.getvalue()
    file_metadata = {
        "title": filename,
        "mimeType": "text/csv",
        "parents": [{"id": folder_id}],
    }
    file = drive.CreateFile(file_metadata)
    file.SetContentString(csv_str)
    file.Upload()
    print("Uploaded file ID:", file["id"])
    return file["id"]


def send_google_chat_notification(webhook_url: str, msg: str):
    try:
        requests = importlib.import_module("requests")
        payload = {"text": f"*{msg}*"}
        response = requests.post(
            webhook_url,
            data=json.dumps(payload),
            headers={"Content-Type": "application/json; charset=UTF-8"},
        )

        if response.status_code == 200:
            print("Notificación enviada a Google Chat.")
        else:
            print(f"Error al enviar: {response.status_code}")
    except Exception as e:
        print(f"Error en la función: {e}")


def _check_sheet_cell_limit(spreadsheet, worksheet, new_rows, new_cols):
    """Print a warning if resizing ``worksheet`` would exceed Sheets' limits.

    The ~10 million cell limit counts the grid cells of every tab in the
    spreadsheet, not only the filled ones.  This is an estimate: it only
    prints and never raises or blocks, so the write itself is not affected.
    """
    if new_cols > _SHEETS_MAX_COLUMNS:
        print(
            f"WARNING: worksheet would have {new_cols:,} columns "
            f"(limit {_SHEETS_MAX_COLUMNS:,}). The write may fail."
        )
    try:
        other_cells = sum(
            ws.row_count * ws.col_count
            for ws in spreadsheet.worksheets()
            if ws.id != worksheet.id
        )
    except Exception as exc:
        print(f"Could not check the spreadsheet cell limit: {exc}")
        return
    current_total = other_cells + worksheet.row_count * worksheet.col_count
    projected_total = other_cells + new_rows * new_cols
    if projected_total > _SHEETS_MAX_CELLS:
        print(
            f"WARNING: spreadsheet would go from {current_total:,} to "
            f"{projected_total:,} cells (limit ~{_SHEETS_MAX_CELLS:,}). "
            "The write may fail."
        )


def _ensure_worksheet_size(spreadsheet, worksheet, needed_rows, needed_cols):
    """Grow ``worksheet`` so it has at least the given rows and columns.

    Never shrinks the grid.  Returns ``True`` if the worksheet was resized.
    """
    current_rows, current_cols = worksheet.row_count, worksheet.col_count
    new_rows = max(current_rows, needed_rows)
    new_cols = max(current_cols, needed_cols)
    if (new_rows, new_cols) == (current_rows, current_cols):
        return False
    _check_sheet_cell_limit(spreadsheet, worksheet, new_rows, new_cols)
    worksheet.resize(rows=new_rows, cols=new_cols)
    print(
        f"Resized worksheet {worksheet.title!r} from "
        f"{current_rows}x{current_cols} to {new_rows}x{new_cols}."
    )
    return True


def update_sheets_in_drive_folder_chunked(
    gc,
    spreadsheet_id,
    worksheet_name,
    df_to_update,
    chunk_size: int = 10000,
    retries: int = 3,
    initial_delay: float = 2.0,
    backoff_factor: float = 2.0,
    clear_first: bool = True,
    include_header: bool = True,
    reset_number_formats: bool = True,
    value_input_option: str = "USER_ENTERED",
    auto_resize: bool = True,
):
    """Update a Google Sheets worksheet with a DataFrame in row chunks.

    With ``auto_resize=True`` (default) the worksheet grid is grown, never
    shrunk, when the DataFrame needs more rows or columns than the sheet has,
    so the write does not fail with an out-of-grid range.  A warning is
    printed if the resize would exceed Sheets' ~10 million cell limit.

    When the worksheet is cleared (``clear_first=True``), existing number
    formats are reset by default, as :func:`update_sheets_in_drive_folder` and
    :func:`update_sheets_in_drive_folder_fast` do, so stale date, currency or
    percentage formats do not alter how the new data is displayed.  Other
    formatting is preserved.  Set ``reset_number_formats=False`` to keep the
    existing formats.  Nothing is reset when ``clear_first=False``.

    ``value_input_option`` controls how Sheets reads the values.  The default,
    ``"USER_ENTERED"``, behaves like :func:`update_sheets_in_drive_folder` and
    :func:`update_sheets_in_drive_folder_fast`: dates and numbers written as
    text become real dates and numbers, and a text cell starting with ``'``
    gets an extra leading ``'`` (like ``gspread_dataframe``) so the first one
    is not consumed as Sheets' text escape.  Use ``"RAW"`` to store every
    value exactly as given (date-like strings stay as text).
    """
    if value_input_option not in ("RAW", "USER_ENTERED"):
        raise ValueError(
            f"value_input_option must be 'RAW' or 'USER_ENTERED', got {value_input_option!r}"
        )
    pd = importlib.import_module("pandas")
    if value_input_option == "USER_ENTERED":
        df_to_update = _escape_leading_apostrophes(df_to_update)

    spreadsheet = gc.open_by_key(spreadsheet_id)
    worksheet = spreadsheet.worksheet(worksheet_name)

    if clear_first:
        worksheet.clear()
        if reset_number_formats:
            spreadsheet.batch_update(
                {
                    "requests": [
                        {
                            "repeatCell": {
                                "range": {"sheetId": worksheet.id},
                                "cell": {"userEnteredFormat": {"numberFormat": {}}},
                                "fields": "userEnteredFormat.numberFormat",
                            }
                        }
                    ]
                }
            )

    n_rows, n_cols = df_to_update.shape
    total_rows_to_write = n_rows + 1 if include_header else n_rows

    if total_rows_to_write == 0:
        print(f"Sheet {spreadsheet_id!r} - {worksheet_name!r}: nothing to write.")
        return

    if auto_resize and n_cols > 0:
        _ensure_worksheet_size(spreadsheet, worksheet, total_rows_to_write, n_cols)

    def _colnum_to_a1(col_num: int) -> str:
        result = ""
        while col_num > 0:
            col_num, rem = divmod(col_num - 1, 26)
            result = chr(65 + rem) + result
        return result

    last_col_letter = _colnum_to_a1(n_cols)

    start_row = 1
    if include_header:
        header_values = [df_to_update.columns.astype(str).tolist()]
        header_range = f"A1:{last_col_letter}1"
        worksheet.update(
            range_name=header_range,
            values=header_values,
            value_input_option=value_input_option,
        )
        start_row = 2

    n_chunks = math.ceil(n_rows / chunk_size)

    for chunk_idx in range(n_chunks):
        row_start = chunk_idx * chunk_size
        row_end = min((chunk_idx + 1) * chunk_size, n_rows)

        chunk_df = df_to_update.iloc[row_start:row_end]
        values = chunk_df.where(pd.notnull(chunk_df), "").values.tolist()

        sheet_row_start = start_row + row_start
        sheet_row_end = sheet_row_start + len(values) - 1
        range_name = f"A{sheet_row_start}:{last_col_letter}{sheet_row_end}"

        attempt = 0
        delay = initial_delay

        while attempt < retries:
            attempt += 1
            try:
                worksheet.update(
                    range_name=range_name,
                    values=values,
                    value_input_option=value_input_option,
                )
                print(
                    f"[chunk {chunk_idx + 1}/{n_chunks}] "
                    f"[attempt {attempt}/{retries}] "
                    f"Wrote rows {row_start}:{row_end} "
                    f"to {spreadsheet_id!r} - {worksheet_name!r}."
                )
                break
            except Exception as e:
                print(
                    f"[chunk {chunk_idx + 1}/{n_chunks}] "
                    f"[attempt {attempt}/{retries}] "
                    f"Failed writing rows {row_start}:{row_end} "
                    f"to {spreadsheet_id!r} - {worksheet_name!r}: {e}"
                )

                if attempt >= retries:
                    print("Exhausted retries for current chunk; giving up.")
                    raise

                print(f"Retrying chunk in {delay} seconds...")
                time.sleep(delay)
                delay *= backoff_factor


def _escape_leading_apostrophes(dataframe):
    """Return a copy with a leading ``'`` doubled in text cells.

    Mirrors ``gspread_dataframe``'s default string escaping, so a value that
    really starts with ``'`` is not read by Sheets as a text-escape prefix.
    """
    escaped = dataframe.copy()
    for column in escaped.columns:
        if escaped[column].dtype == object or str(escaped[column].dtype) in (
            "string",
            "str",
        ):
            escaped[column] = escaped[column].map(
                lambda value: "'" + value
                if isinstance(value, str) and value.startswith("'")
                else value
            )
    return escaped


def update_sheets_in_drive_folder_fast(
    gc,
    spreadsheet_id,
    worksheet_name,
    df_to_update,
    retries: int = 3,
    initial_delay: float = 2.0,
    backoff_factor: float = 2.0,
    reset_number_formats: bool = True,
):
    """Write a DataFrame to a specific worksheet via the Sheets ``pasteData`` API.

    Uploads the DataFrame as a single CSV payload using the ``pasteData``
    ``batchUpdate`` request.  Compared to :func:`update_sheets_in_drive_folder`
    this is significantly faster for small-to-medium tables (up to ~50 k rows)
    and, critically, **preserves the worksheet's ``sheetId``** and all other
    tabs in the workbook.  For very large tables (≳400 k rows) the payload
    may exceed the API size limit; use
    :func:`update_sheets_in_drive_folder_chunked` instead.

    Parameters
    ----------
    gc : gspread.Client
        Authenticated gspread client.
    spreadsheet_id : str
        Drive ID of the target Google Sheet.
    worksheet_name : str
        Name of the worksheet to overwrite.  The sheet is created if it does
        not exist.
    df_to_update : pandas.DataFrame
        Data to write.
    retries : int, default 3
        Total number of attempts for each internal API call.
    initial_delay : float, default 2.0
        Seconds to wait before the first retry.
    backoff_factor : float, default 2.0
        Multiplier applied to the delay after each failed attempt.
    reset_number_formats : bool, default True
        Reset existing number formats before pasting, as
        :func:`update_sheets_in_drive_folder` does, so stale date, currency or
        percentage formats do not alter how the new data is displayed.  Other
        formatting is preserved.  Skipped when the worksheet is newly created.

    Returns
    -------
    int
        The ``sheetId`` of the written worksheet.

    Notes
    -----
    Text cells starting with ``'`` get an extra leading ``'`` (like
    ``gspread_dataframe``) so the first one is not consumed as Sheets' text
    escape.  A missing worksheet is created; any other error is raised.
    """
    gspread_exceptions = _require_module("gspread.exceptions", "drive")
    csv_data = _escape_leading_apostrophes(df_to_update).to_csv(index=False)

    def _retry(step, method, *args, **kwargs):
        attempt = 0
        delay = initial_delay
        while attempt < retries:
            attempt += 1
            try:
                return method(*args, **kwargs)
            except gspread_exceptions.WorksheetNotFound:
                raise
            except Exception as exc:
                if attempt >= retries:
                    raise
                print(
                    f"[{step}: attempt {attempt}/{retries}] {exc}. "
                    f"Retrying in {delay}s..."
                )
                time.sleep(delay)
                delay *= backoff_factor

    spreadsheet = _retry("Open spreadsheet", gc.open_by_key, spreadsheet_id)
    spreadsheet_title = spreadsheet.title

    created = False
    try:
        ws = _retry("Get worksheet", spreadsheet.worksheet, worksheet_name)
    except gspread_exceptions.WorksheetNotFound:
        ws = _retry(
            "Add worksheet",
            spreadsheet.add_worksheet,
            title=worksheet_name,
            rows=1,
            cols=1,
        )
        created = True
    if not created:
        _retry("Clear worksheet", ws.clear)

    requests = []
    if reset_number_formats and not created:
        requests.append(
            {
                "repeatCell": {
                    "range": {"sheetId": ws.id},
                    "cell": {"userEnteredFormat": {"numberFormat": {}}},
                    "fields": "userEnteredFormat.numberFormat",
                }
            }
        )
    requests.append(
        {
            "pasteData": {
                "coordinate": {
                    "sheetId": ws.id,
                    "rowIndex": 0,
                    "columnIndex": 0,
                },
                "data": csv_data,
                "type": "PASTE_NORMAL",
                "delimiter": ",",
            }
        }
    )

    _retry(
        "Paste data",
        gc.http_client.batch_update,
        spreadsheet_id,
        {"requests": requests},
    )

    print(
        f"Google Sheet {spreadsheet_title!r} - {worksheet_name!r} "
        f"updated via pasteData (sheetId={ws.id})."
    )
    return ws.id


def insert_value_by_row_id_and_column_name(
    gc,
    spreadsheet_id: str,
    worksheet_name: str,
    row_id,
    column_name: str,
    value_to_insert,
    id_col: int = 1,
    header_row: int = 1,
    retries: int = 3,
    initial_delay: float = 2.0,
    backoff_factor: float = 2.0,
):
    """Insert/update a value in a column by matching the row ID."""
    attempt = 0
    delay = initial_delay

    while attempt < retries:
        attempt += 1
        try:
            spreadsheet = gc.open_by_key(spreadsheet_id)
            worksheet = spreadsheet.worksheet(worksheet_name)

            headers = worksheet.row_values(header_row)
            headers_normalized = [str(h).strip() for h in headers]

            if column_name not in headers_normalized:
                raise ValueError(
                    f"Column {column_name!r} not found in header row {header_row}."
                )

            target_col = headers_normalized.index(column_name) + 1

            id_values = worksheet.col_values(id_col)
            row_id_str = str(row_id).strip()

            matched_row = None
            for i, current_id in enumerate(id_values, start=1):
                if str(current_id).strip() == row_id_str:
                    matched_row = i
                    break

            if matched_row is None:
                raise ValueError(f"Row ID {row_id!r} not found in column {id_col}.")

            worksheet.update_cell(matched_row, target_col, value_to_insert)

            print(
                f"[attempt {attempt}/{retries}] "
                f"Updated sheet {spreadsheet_id!r} - {worksheet_name!r}: "
                f"row_id={row_id!r}, matched_row={matched_row}, "
                f"column_name={column_name!r}, value={value_to_insert!r}"
            )

            return {
                "updated": True,
                "row_id": row_id,
                "matched_row": matched_row,
                "column_name": column_name,
                "value_inserted": value_to_insert,
            }
        except Exception as e:
            print(
                f"[attempt {attempt}/{retries}] "
                f"Failed to insert value into sheet {spreadsheet_id!r} - {worksheet_name!r}: {e}"
            )

            if attempt >= retries:
                print("Exhausted all retries; giving up.")
                raise

            print(f"Retrying in {delay} seconds...")
            time.sleep(delay)
            delay *= backoff_factor
