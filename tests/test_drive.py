import sys
import types

import pandas as pd

from automarket_utils.drive import (
    create_folder_in_drive_folder,
    get_last_modification_date_drive,
    read_from_google_sheets,
    update_sheets_in_drive_folder,
    update_sheets_in_drive_folder_chunked,
    update_sheets_in_drive_folder_fast,
)


class FakeFile:
    def __init__(self, revisions=None, dataframe=None, file_id=None):
        self._revisions = revisions or []
        self.result = dataframe
        self._id = file_id

    def GetRevisions(self):
        return self._revisions

    def GetContentFile(self, file_name):
        self.file_name = file_name

    def Upload(self):
        self.uploaded = True

    def __getitem__(self, key):
        if key == "id":
            return self._id
        raise KeyError(key)


class FakeSheet:
    def __init__(self, title, dataframe):
        self.title = title
        self.sheet1 = self
        self._dataframe = dataframe

    def worksheet(self, name):
        return self


class FakeClient:
    def __init__(self, dataframe):
        self._spreadsheet = FakeSheet("Demo Sheet", dataframe)

    def open_by_key(self, spreadsheet_id):
        return self._spreadsheet


class FakeUpdateSheet:
    title = "Demo Sheet"

    def __init__(self):
        self.id = 42
        self.cleared = False
        self.batch_requests = []

    def worksheet(self, name):
        return self

    def clear(self):
        self.cleared = True

    def batch_update(self, body):
        self.batch_requests.append(body)


class FakeUpdateClient:
    def __init__(self):
        self._spreadsheet = FakeUpdateSheet()

    def open_by_key(self, spreadsheet_id):
        return self._spreadsheet


def test_get_last_modification_date_drive():
    drive = types.SimpleNamespace(
        CreateFile=lambda payload: FakeFile(
            revisions=[{"modifiedDate": "2024-06-01T06:00:00Z"}]
        )
    )

    assert get_last_modification_date_drive(drive, "sheet-id") == "2024-06-01"


def test_read_from_google_sheets(monkeypatch):
    expected = pd.DataFrame({"a": [1, 2]})
    fake_client = FakeClient(expected)

    fake_module = types.SimpleNamespace(
        get_as_dataframe=lambda worksheet, **kwargs: worksheet._dataframe,
        set_with_dataframe=lambda *args, **kwargs: None,
    )
    monkeypatch.setitem(sys.modules, "gspread_dataframe", fake_module)

    result = read_from_google_sheets(fake_client, "sheet-id")

    pd.testing.assert_frame_equal(result, expected)


def test_create_folder_in_drive_folder(capsys):
    captured_payload = {}

    def create_file(payload):
        captured_payload.update(payload)
        return FakeFile(file_id="new-folder-id")

    drive = types.SimpleNamespace(CreateFile=create_file)

    result = create_folder_in_drive_folder(drive, "Demo Folder", "parent-folder-id")

    assert result == "new-folder-id"
    assert captured_payload == {
        "title": "Demo Folder",
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [{"id": "parent-folder-id"}],
    }
    assert "Created folder ID: new-folder-id" in capsys.readouterr().out


def test_update_sheets_resets_existing_number_formats(monkeypatch):
    writes = []
    fake_module = types.SimpleNamespace(
        set_with_dataframe=lambda worksheet, dataframe: writes.append(
            (worksheet, dataframe)
        )
    )
    monkeypatch.setitem(sys.modules, "gspread_dataframe", fake_module)
    client = FakeUpdateClient()
    dataframe = pd.DataFrame({"quantity": [1, 2]})

    update_sheets_in_drive_folder(client, "sheet-id", "Data", dataframe)

    assert client._spreadsheet.cleared
    assert writes == [(client._spreadsheet, dataframe)]
    assert client._spreadsheet.batch_requests == [
        {
            "requests": [
                {
                    "repeatCell": {
                        "range": {"sheetId": 42},
                        "cell": {"userEnteredFormat": {"numberFormat": {}}},
                        "fields": "userEnteredFormat.numberFormat",
                    }
                }
            ]
        }
    ]


def test_update_sheets_can_keep_existing_number_formats(monkeypatch):
    fake_module = types.SimpleNamespace(set_with_dataframe=lambda *args: None)
    monkeypatch.setitem(sys.modules, "gspread_dataframe", fake_module)
    client = FakeUpdateClient()

    update_sheets_in_drive_folder(
        client,
        "sheet-id",
        "Data",
        pd.DataFrame({"quantity": [1]}),
        reset_number_formats=False,
    )

    assert client._spreadsheet.batch_requests == []


class FakeFastWorksheet:
    id = 7

    def __init__(self):
        self.cleared = False

    def clear(self):
        self.cleared = True


class FakeFastSpreadsheet:
    title = "Demo Sheet"

    def __init__(self, existing=True):
        self.ws = FakeFastWorksheet()
        self.existing = existing
        self.added = None

    def worksheet(self, name):
        if not self.existing:
            import gspread

            raise gspread.exceptions.WorksheetNotFound(name)
        return self.ws

    def add_worksheet(self, title, rows, cols):
        self.added = title
        return self.ws


class FakeFastClient:
    def __init__(self, existing=True):
        self.spreadsheet = FakeFastSpreadsheet(existing)
        self.calls = []
        self.http_client = self

    def open_by_key(self, spreadsheet_id):
        return self.spreadsheet

    def batch_update(self, spreadsheet_id, body):
        self.calls.append(body)


def test_update_sheets_fast_resets_formats_before_paste():
    client = FakeFastClient()

    sheet_id = update_sheets_in_drive_folder_fast(
        client, "sheet-id", "Data", pd.DataFrame({"a": [1]})
    )

    assert sheet_id == 7
    assert client.spreadsheet.ws.cleared
    requests = client.calls[0]["requests"]
    assert list(requests[0]) == ["repeatCell"]
    assert requests[0]["repeatCell"]["fields"] == "userEnteredFormat.numberFormat"
    assert list(requests[1]) == ["pasteData"]


def test_update_sheets_fast_can_keep_formats():
    client = FakeFastClient()

    update_sheets_in_drive_folder_fast(
        client,
        "sheet-id",
        "Data",
        pd.DataFrame({"a": [1]}),
        reset_number_formats=False,
    )

    assert [list(r)[0] for r in client.calls[0]["requests"]] == ["pasteData"]


def test_update_sheets_fast_creates_missing_sheet_without_reset(capsys):
    client = FakeFastClient(existing=False)

    update_sheets_in_drive_folder_fast(
        client, "sheet-id", "New", pd.DataFrame({"a": [1]})
    )

    assert client.spreadsheet.added == "New"
    assert not client.spreadsheet.ws.cleared
    assert [list(r)[0] for r in client.calls[0]["requests"]] == ["pasteData"]


def test_update_sheets_fast_escapes_leading_apostrophe():
    client = FakeFastClient()
    dataframe = pd.DataFrame({"t": ["'abc", "ok", None], "n": [1, 2, 3]})

    update_sheets_in_drive_folder_fast(client, "sheet-id", "Data", dataframe)

    data = client.calls[0]["requests"][-1]["pasteData"]["data"]
    assert "''abc" in data
    assert dataframe["t"][0] == "'abc"


def test_update_sheets_fast_propagates_non_missing_errors():
    client = FakeFastClient()

    def boom(name):
        raise RuntimeError("quota")

    client.spreadsheet.worksheet = boom

    try:
        update_sheets_in_drive_folder_fast(
            client, "sheet-id", "Data", pd.DataFrame({"a": [1]}), retries=1
        )
    except RuntimeError as exc:
        assert "quota" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")
    assert client.spreadsheet.added is None


class FakeChunkedSheet(FakeUpdateSheet):
    def __init__(self):
        super().__init__()
        self.events = []
        self.updates = []
        self.row_count = 1000
        self.col_count = 26
        self.resizes = []
        self.other_sheets = []

    def worksheets(self):
        return [self, *self.other_sheets]

    def resize(self, rows, cols):
        self.resizes.append((rows, cols))
        self.row_count, self.col_count = rows, cols
        self.events.append("resize")

    def clear(self):
        super().clear()
        self.events.append("clear")

    def batch_update(self, body):
        super().batch_update(body)
        self.events.append("reset_formats")

    def update(self, range_name, values, value_input_option):
        self.updates.append((range_name, values, value_input_option))
        self.events.append("update")


class FakeChunkedClient:
    def __init__(self):
        self._spreadsheet = FakeChunkedSheet()

    def open_by_key(self, spreadsheet_id):
        return self._spreadsheet


RESET_FORMATS_REQUEST = {
    "requests": [
        {
            "repeatCell": {
                "range": {"sheetId": 42},
                "cell": {"userEnteredFormat": {"numberFormat": {}}},
                "fields": "userEnteredFormat.numberFormat",
            }
        }
    ]
}


def test_update_sheets_chunked_resets_formats_after_clear_and_before_writing():
    client = FakeChunkedClient()
    dataframe = pd.DataFrame({"quantity": [1, 2, 3]})

    update_sheets_in_drive_folder_chunked(
        client, "sheet-id", "Data", dataframe, chunk_size=2
    )

    sheet = client._spreadsheet
    assert sheet.batch_requests == [RESET_FORMATS_REQUEST]
    # clear -> reset formats -> header -> 2 chunks of data
    assert sheet.events == ["clear", "reset_formats", "update", "update", "update"]
    # default: USER_ENTERED, like the normal and fast writers
    assert [call[2] for call in sheet.updates] == ["USER_ENTERED"] * 3


def test_update_sheets_chunked_can_keep_existing_number_formats():
    client = FakeChunkedClient()

    update_sheets_in_drive_folder_chunked(
        client,
        "sheet-id",
        "Data",
        pd.DataFrame({"quantity": [1]}),
        reset_number_formats=False,
    )

    sheet = client._spreadsheet
    assert sheet.batch_requests == []
    assert sheet.events == ["clear", "update", "update"]


def test_update_sheets_chunked_does_not_reset_formats_without_clearing():
    client = FakeChunkedClient()

    update_sheets_in_drive_folder_chunked(
        client,
        "sheet-id",
        "Data",
        pd.DataFrame({"quantity": [1]}),
        clear_first=False,
    )

    sheet = client._spreadsheet
    assert not sheet.cleared
    assert sheet.batch_requests == []


def test_update_sheets_chunked_writes_user_entered_by_default_so_dates_are_real_dates():
    client = FakeChunkedClient()
    dataframe = pd.DataFrame({"fecha": ["2026-12-01", "2026-12-02"], "n": [1, 2]})

    update_sheets_in_drive_folder_chunked(client, "sheet-id", "Data", dataframe)

    sheet = client._spreadsheet
    assert {call[2] for call in sheet.updates} == {"USER_ENTERED"}
    header, data = sheet.updates
    assert header[1] == [["fecha", "n"]]
    assert data[1] == [["2026-12-01", 1], ["2026-12-02", 2]]


def test_update_sheets_chunked_can_write_raw():
    client = FakeChunkedClient()

    update_sheets_in_drive_folder_chunked(
        client,
        "sheet-id",
        "Data",
        pd.DataFrame({"fecha": ["2026-12-01"]}),
        value_input_option="RAW",
    )

    assert {call[2] for call in client._spreadsheet.updates} == {"RAW"}


def test_update_sheets_chunked_escapes_leading_apostrophe_when_user_entered():
    client = FakeChunkedClient()
    dataframe = pd.DataFrame({"texto": ["'abc", "normal"]})

    update_sheets_in_drive_folder_chunked(client, "sheet-id", "Data", dataframe)

    data = client._spreadsheet.updates[1][1]
    assert data == [["''abc"], ["normal"]]
    # the caller's DataFrame is not modified
    assert dataframe["texto"].tolist() == ["'abc", "normal"]


def test_update_sheets_chunked_keeps_leading_apostrophe_untouched_when_raw():
    client = FakeChunkedClient()

    update_sheets_in_drive_folder_chunked(
        client,
        "sheet-id",
        "Data",
        pd.DataFrame({"texto": ["'abc"]}),
        value_input_option="RAW",
    )

    assert client._spreadsheet.updates[1][1] == [["'abc"]]


def test_update_sheets_chunked_rejects_unknown_value_input_option():
    client = FakeChunkedClient()

    try:
        update_sheets_in_drive_folder_chunked(
            client,
            "sheet-id",
            "Data",
            pd.DataFrame({"a": [1]}),
            value_input_option="OTRO",
        )
    except ValueError as error:
        assert "OTRO" in str(error)
    else:
        raise AssertionError("expected ValueError")
    assert client._spreadsheet.events == []



class FakeOtherSheet:
    def __init__(self, rows, cols, sheet_id=7):
        self.row_count = rows
        self.col_count = cols
        self.id = sheet_id


def test_update_sheets_chunked_does_not_resize_when_df_fits(capsys):
    client = FakeChunkedClient()
    dataframe = pd.DataFrame({"a": [1, 2, 3]})

    update_sheets_in_drive_folder_chunked(client, "sheet-id", "Data", dataframe)

    assert client._spreadsheet.resizes == []
    assert "Resized" not in capsys.readouterr().out


def test_update_sheets_chunked_grows_rows_when_df_needs_more(capsys):
    client = FakeChunkedClient()
    client._spreadsheet.row_count = 3
    dataframe = pd.DataFrame({"a": [1, 2, 3, 4, 5]})

    update_sheets_in_drive_folder_chunked(client, "sheet-id", "Data", dataframe)

    sheet = client._spreadsheet
    # 5 data rows + header = 6 rows; columns untouched
    assert sheet.resizes == [(6, 26)]
    # resize happens after clear/reset and before the first write
    assert sheet.events[:3] == ["clear", "reset_formats", "resize"]
    assert "Resized" in capsys.readouterr().out


def test_update_sheets_chunked_grows_columns_when_df_needs_more():
    client = FakeChunkedClient()
    client._spreadsheet.col_count = 2
    dataframe = pd.DataFrame({"a": [1], "b": [2], "c": [3], "d": [4]})

    update_sheets_in_drive_folder_chunked(client, "sheet-id", "Data", dataframe)

    assert client._spreadsheet.resizes == [(1000, 4)]


def test_update_sheets_chunked_never_shrinks_the_grid():
    client = FakeChunkedClient()
    client._spreadsheet.row_count = 10
    client._spreadsheet.col_count = 2
    # needs more rows but fewer columns than the sheet already has
    dataframe = pd.DataFrame({"a": range(20)})

    update_sheets_in_drive_folder_chunked(client, "sheet-id", "Data", dataframe)

    assert client._spreadsheet.resizes == [(21, 2)]


def test_update_sheets_chunked_auto_resize_can_be_disabled():
    client = FakeChunkedClient()
    client._spreadsheet.row_count = 3
    dataframe = pd.DataFrame({"a": [1, 2, 3, 4, 5]})

    update_sheets_in_drive_folder_chunked(
        client, "sheet-id", "Data", dataframe, auto_resize=False
    )

    assert client._spreadsheet.resizes == []


def test_update_sheets_chunked_warns_when_resize_exceeds_cell_limit(capsys):
    client = FakeChunkedClient()
    sheet = client._spreadsheet
    sheet.row_count = 1
    sheet.other_sheets = [FakeOtherSheet(rows=400_000, cols=24)]  # 9.6M cells
    dataframe = pd.DataFrame({"a": range(100_000), "b": 1, "c": 2, "d": 3})

    update_sheets_in_drive_folder_chunked(client, "sheet-id", "Data", dataframe)

    out = capsys.readouterr().out
    assert "WARNING: spreadsheet would go from" in out
    # the warning never blocks the write nor the resize
    assert sheet.resizes
    assert sheet.updates


def test_update_sheets_chunked_no_warning_when_under_cell_limit(capsys):
    client = FakeChunkedClient()
    client._spreadsheet.row_count = 3
    dataframe = pd.DataFrame({"a": [1, 2, 3, 4, 5]})

    update_sheets_in_drive_folder_chunked(client, "sheet-id", "Data", dataframe)

    assert "WARNING" not in capsys.readouterr().out
