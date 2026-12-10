import csv
import importlib
from pathlib import Path
import pandas as pd

SUPPORTED_ENGINES = ("pandas", "polars")


def validate_engine(engine: str | None = "pandas") -> str:
    """Validate the tabular processing engine and verify optional polars availability."""
    if engine is None:
        return "pandas"
    if not isinstance(engine, str):
        raise ValueError(f"Invalid engine {engine!r}. Choose 'pandas' or 'polars'.")

    normalized = engine.strip().lower()
    if normalized not in SUPPORTED_ENGINES:
        raise ValueError(
            f"Unsupported engine '{engine}'. Choose 'pandas' or 'polars'."
        )

    if normalized == "polars":
        try:
            importlib.import_module("polars")
        except ImportError as exc:
            raise ImportError(
                "Engine 'polars' was selected, but 'polars' is not installed. "
                "Install the optional dependency with: pip install csmanip[polars]"
            ) from exc

    return normalized


def _get_polars():
    """Import polars lazily only when the polars engine is active."""
    validate_engine("polars")
    return importlib.import_module("polars")


class DataProcessing:
    global target
    global neighborA
    global neighborB
    global neighborC
    global download_path
    target = neighborA = neighborB = neighborC = download_path = ''

    def __init__(self, engine: str = "pandas"):
        self.engine = validate_engine(engine)
        self.target = target
        self.neighborA = neighborA
        self.neighborB = neighborB
        self.neighborC = neighborC
        self.download_path = download_path

    def find_columns(self, header_line: str, sample_line: str) -> tuple[int, int, int]:
        # procura_colunas
        """
        Find the columns of precipitation, tmax and tmin
        """
        print("Entrou dataP find_columns")
        station = (str(sample_line).split(' '))[2]
        station = station.strip("]").strip("'")

        if station[0] != 'A':
            col_prec = 3
            col_tmax = 4
            col_tmin = 6
        else:
            col_prec = 1
            col_tmax = 4
            col_tmin = 6

        return col_prec, col_tmax, col_tmin

    def _read_and_clean_station(self, path: str):
        """Read a raw INMET/CSManip CSV and return cleaned columns using the active engine."""
        invalid_tokens = ["", "null", "nan", "none"]
        clean_cols = ["year", "month", "day", "prec", "tmax", "tmin"]

        if self.engine == "polars":
            pl = _get_polars()
            df = pl.read_csv(
                path,
                separator=";",
                skip_rows=10,
                has_header=True,
                columns=[0, 1, 2, 3],
                infer_schema_length=0,
                null_values=[],
                raise_if_empty=False,
                truncate_ragged_lines=True,
            )
            if df.is_empty():
                return pl.DataFrame(
                    schema={
                        "year": pl.Int64,
                        "month": pl.Int64,
                        "day": pl.Int64,
                        "prec": pl.Utf8,
                        "tmax": pl.Utf8,
                        "tmin": pl.Utf8,
                    }
                )
            df = df.rename(dict(zip(df.columns, ["date", "prec", "tmax", "tmin"])))
            df = (
                df.with_columns([
                    pl.col(c).str.strip_chars()
                    for c in ("date", "prec", "tmax", "tmin")
                ])
                .filter(
                    (pl.col("date") != "")
                    & (~pl.col("prec").str.to_lowercase().is_in(invalid_tokens))
                    & (~pl.col("tmax").str.to_lowercase().is_in(invalid_tokens))
                    & (~pl.col("tmin").str.to_lowercase().is_in(invalid_tokens))
                )
            )
            if df.is_empty():
                return pl.DataFrame(
                    schema={
                        "year": pl.Int64,
                        "month": pl.Int64,
                        "day": pl.Int64,
                        "prec": pl.Utf8,
                        "tmax": pl.Utf8,
                        "tmin": pl.Utf8,
                    }
                )
            return (
                df.with_columns(pl.col("date").str.split_exact("-", 2).alias("_parts"))
                .with_columns(
                    pl.col("_parts").struct.field("field_0").cast(pl.Int64).alias("year"),
                    pl.col("_parts").struct.field("field_1").cast(pl.Int64).alias("month"),
                    pl.col("_parts").struct.field("field_2").cast(pl.Int64).alias("day"),
                    pl.col("prec").str.replace_all(",", ".", literal=True),
                    pl.col("tmax").str.replace_all(",", ".", literal=True),
                    pl.col("tmin").str.replace_all(",", ".", literal=True),
                )
                .select(clean_cols)
            )

        try:
            df = pd.read_csv(
                path,
                sep=";",
                skiprows=10,
                usecols=[0, 1, 2, 3],
                names=["date", "prec", "tmax", "tmin"],
                header=0,
                dtype=str,
                keep_default_na=False,
                skip_blank_lines=True,
            )
        except pd.errors.EmptyDataError:
            return pd.DataFrame(columns=clean_cols)

        if df.empty:
            return pd.DataFrame(columns=clean_cols)

        for col in ("date", "prec", "tmax", "tmin"):
            df[col] = df[col].str.strip()

        mask = (
            (df["date"] != "")
            & (~df["prec"].str.lower().isin(invalid_tokens))
            & (~df["tmax"].str.lower().isin(invalid_tokens))
            & (~df["tmin"].str.lower().isin(invalid_tokens))
        )
        df = df.loc[mask].copy()
        if df.empty:
            return pd.DataFrame(columns=clean_cols)

        parts = df["date"].str.split("-", n=2, expand=True)
        df["year"] = parts[0].astype(int)
        df["month"] = parts[1].astype(int)
        df["day"] = parts[2].astype(int)
        for col in ("prec", "tmax", "tmin"):
            df[col] = df[col].str.replace(",", ".", regex=False)

        return df[clean_cols].reset_index(drop=True)

    def _iter_df_rows(self, df):
        """Yield row tuples from either a pandas or polars DataFrame."""
        if self.engine == "polars":
            return df.iter_rows()
        return df.itertuples(index=False, name=None)

    def _write_clean_file(self, df, output_path: str) -> int:
        """Write cleaned station rows to a `*_clean.txt` file and return row count."""
        count = 0
        with open(output_path, "w") as out_f:
            for row in self._iter_df_rows(df):
                formatted = ",".join(f"'{cell}'" for cell in row)
                out_f.write(f"{formatted}\n")
                count += 1
        return count

    def _read_clean_df(self, path: str):
        """Load a `*_clean.txt` file into a typed pandas or polars DataFrame."""
        cols = ["year", "month", "day", "prec", "tmax", "tmin"]
        if self.engine == "polars":
            pl = _get_polars()
            df = pl.read_csv(
                path,
                separator=",",
                has_header=False,
                infer_schema_length=0,
                null_values=[],
                raise_if_empty=False,
            )
            if df.is_empty():
                return pl.DataFrame(
                    schema={
                        "year": pl.Int64,
                        "month": pl.Int64,
                        "day": pl.Int64,
                        "prec": pl.Utf8,
                        "tmax": pl.Utf8,
                        "tmin": pl.Utf8,
                    }
                )
            df = df.rename(dict(zip(df.columns, cols)))
            return df.with_columns([
                pl.col("year").str.strip_chars().str.replace_all("'", "", literal=True).str.replace_all(" ", "", literal=True).cast(pl.Int64),
                pl.col("month").str.strip_chars().str.replace_all("'", "", literal=True).str.replace_all(" ", "", literal=True).cast(pl.Int64),
                pl.col("day").str.strip_chars().str.replace_all("'", "", literal=True).str.replace_all(" ", "", literal=True).cast(pl.Int64),
                pl.col("prec").str.strip_chars().str.replace_all("'", "", literal=True).str.replace_all(" ", "", literal=True),
                pl.col("tmax").str.strip_chars().str.replace_all("'", "", literal=True).str.replace_all(" ", "", literal=True),
                pl.col("tmin").str.strip_chars().str.replace_all("'", "", literal=True).str.replace_all(" ", "", literal=True),
            ])

        try:
            df = pd.read_csv(path, sep=",", header=None, names=cols, dtype=str, keep_default_na=False)
        except pd.errors.EmptyDataError:
            return pd.DataFrame(columns=cols)
        if df.empty:
            return pd.DataFrame(columns=cols)

        for col in cols:
            df[col] = df[col].str.strip().str.replace("'", "", regex=False).str.replace(" ", "", regex=False)
        for col in ("year", "month", "day"):
            df[col] = df[col].astype(int)
        return df

    def _join_and_write_common(
        self,
        dfs: list,
        counts: list[int],
        common_out_path: str,
        buff_out_path: str,
        quoted: bool = True,
    ) -> None:
        """Inner-join the 4 station DataFrames on (year, month, day) and write output files."""
        t1, t2, t3, t4 = counts
        suffixes = ("t", "a", "b", "c")
        join_keys = ["year", "month", "day"]

        if self.engine == "polars":
            pl = _get_polars()
            if any(df.is_empty() for df in dfs):
                common_count = 0
                joined_rows = []
            else:
                start_year = max(int(df["year"][0]) for df in dfs)
                prepared = [
                    df.filter(pl.col("year") >= start_year).rename({
                        "prec": f"prec_{s}",
                        "tmax": f"tmax_{s}",
                        "tmin": f"tmin_{s}",
                    })
                    for df, s in zip(dfs, suffixes)
                ]
                merged = prepared[0]
                for nxt in prepared[1:]:
                    merged = merged.join(nxt, on=join_keys, how="inner", maintain_order="left")
                common_count = merged.height
                joined_rows = merged.iter_rows()
        else:
            if any(df.empty for df in dfs):
                common_count = 0
                joined_rows = []
            else:
                start_year = max(int(df["year"].iloc[0]) for df in dfs)
                prepared = [
                    df.loc[df["year"] >= start_year].rename(
                        columns={"prec": f"prec_{s}", "tmax": f"tmax_{s}", "tmin": f"tmin_{s}"}
                    )
                    for df, s in zip(dfs, suffixes)
                ]
                merged = prepared[0]
                for nxt in prepared[1:]:
                    merged = merged.merge(nxt, on=join_keys, how="inner", sort=False)
                common_count = len(merged)
                joined_rows = merged.itertuples(index=False, name=None)

        with open(common_out_path, "w") as f_out:
            for row in joined_rows:
                if quoted:
                    line = ";".join(f"'{cell}'" for cell in row)
                else:
                    line = ";".join(map(str, row))
                f_out.write(f"{line};\n")

        with open(buff_out_path, "w") as f_buff:
            f_buff.write(f"{common_count} {t1} {t2} {t3} {t4}")

    def get_processed_data(self) -> None:
        # get_data_trada
        """
        Generates the files with the processed data for use
        """
        print("Entrou dataP get_processed_data")
        files = [self.target, self.neighborA, self.neighborB, self.neighborC]
        output_files = [
            f"{self.download_path}/target_clean.txt",
            f"{self.download_path}/neighborA_clean.txt",
            f"{self.download_path}/neighborB_clean.txt",
            f"{self.download_path}/neighborC_clean.txt",
        ]

        with open("end.txt", "w") as f:
            f.write(
                "\n".join(
                    output_files
                    + [
                        f"{self.download_path}/common_data.csv",
                        f"{self.download_path}/buff.txt",
                        f"{self.download_path}/Coordinates.txt",
                    ]
                )
            )

        cleaned_dfs = []
        counts = []
        for path, out_path in zip(files, output_files):
            with open(path) as f:
                header_lines = [next(f, "") for _ in range(11)]
            if len(header_lines) >= 11:
                self.find_columns(header_lines[10].strip().split(";"), header_lines[1].strip().split(";"))

            df = self._read_and_clean_station(path)
            count = self._write_clean_file(df, out_path)
            cleaned_dfs.append(df)
            counts.append(count)

        self.get_coordinates()
        self._join_and_write_common(
            cleaned_dfs,
            counts,
            f"{self.download_path}/common_data.csv",
            f"{self.download_path}/buff.txt",
            quoted=True,
        )

    def common_data(self) -> None:
        # dadosc
        clean_paths = [
            f"{self.download_path}/target_clean.txt",
            f"{self.download_path}/neighborA_clean.txt",
            f"{self.download_path}/neighborB_clean.txt",
            f"{self.download_path}/neighborC_clean.txt",
        ]
        dfs = [self._read_clean_df(p) for p in clean_paths]
        counts = [self._row_count(df) for df in dfs]
        self._join_and_write_common(
            dfs,
            counts,
            f"{self.download_path}/common_data.txt",
            f"{self.download_path}/buff.txt",
            quoted=False,
        )

    def common_data_2(self) -> None:
        # dadosc2
        clean_paths = [
            f"{self.download_path}/target_clean.txt",
            f"{self.download_path}/neighborA_clean.txt",
            f"{self.download_path}/neighborB_clean.txt",
            f"{self.download_path}/neighborC_clean.txt",
        ]
        dfs = [self._read_clean_df(p) for p in clean_paths]
        counts = [self._row_count(df) for df in dfs]
        self._join_and_write_common(
            dfs,
            counts,
            f"{self.download_path}/common_data.csv",
            f"{self.download_path}/buff.txt",
            quoted=True,
        )

    def _row_count(self, df) -> int:
        if self.engine == "polars":
            return df.height
        return len(df)

    def _read_delimited_strings(
        self, file_path: str, sep: str, drop_trailing_empty: bool = False
    ) -> list[list[str]]:
        """Read a cleaned CSV/TXT file into a list of string rows using the active engine."""
        if self.engine == "polars":
            pl = _get_polars()
            df = pl.read_csv(
                file_path,
                separator=sep,
                has_header=False,
                infer_schema_length=0,
                null_values=[],
                raise_if_empty=False,
            )
            if df.is_empty():
                return []
            if drop_trailing_empty and df.width > 1:
                last_col = df.columns[-1]
                if df.select(pl.col(last_col).str.strip_chars() == "").to_series().all():
                    df = df.select(df.columns[:-1])
            df = df.select([
                pl.col(c)
                .str.strip_chars()
                .str.replace_all("'", "", literal=True)
                .str.replace_all(" ", "", literal=True)
                for c in df.columns
            ])
            return [list(row) for row in df.iter_rows()]

        try:
            df = pd.read_csv(
                file_path,
                sep=sep,
                header=None,
                dtype=str,
                keep_default_na=False,
            )
        except pd.errors.EmptyDataError:
            return []

        if df.empty:
            return []

        if drop_trailing_empty and df.shape[1] > 1:
            if (df.iloc[:, -1].str.strip() == "").all():
                df = df.iloc[:, :-1]

        for col in df.columns:
            df[col] = (
                df[col]
                .str.strip()
                .str.replace("'", "", regex=False)
                .str.replace(" ", "", regex=False)
            )
        return df.values.tolist()

    def load_clean_file(self, file_path: str) -> list[list[str]]:
        """Load a `*_clean.txt` file directly by path using the active engine."""
        return self._read_delimited_strings(file_path, sep=",", drop_trailing_empty=False)

    def prepare_common_data(self, dir):
        # prepara_dadosc
        """
        Prepares the data in common for later use
        """
        prepared_data = self._read_delimited_strings(dir, sep=",", drop_trailing_empty=False)
        return prepared_data, len(prepared_data)

    def load_data_file(self, option: str) -> list:
        """
        Receives a string with the city selected,
        open the file of the selected city and returns a list with the data
        """
        # nova retorna_arq
        print("Entrou dataP load_data_file")
        with open('end.txt') as arq:
            paths = [line.strip() for line in arq]

        option_map = {
            'Target city': 0,
            'Neighbor A': 1,
            'Neighbor B': 2,
            'Neighbor C': 3,
            'Common data': 4,
        }
        if option not in option_map:
            raise ValueError(f"Invalid option: '{option}'")

        di = paths[option_map[option]]
        if option == 'Common data':
            return self._read_delimited_strings(di, sep=";", drop_trailing_empty=True)
        return self._read_delimited_strings(di, sep=",", drop_trailing_empty=False)

    def get_year_range(self, option: str):
        # get_range
        print("Entrou dataP get_year_range")
        with open('end.txt') as file:
            paths = [line.strip() for line in file]

        options = {
            'Target city': 0,
            'Neighbor A': 1,
            'Neighbor B': 2,
            'Neighbor C': 3,
            'Common data': 4,
        }

        index = options.get(option)
        if index is None or index >= len(paths):
            raise ValueError(f"Invalid option or index out of range: '{option}'")

        selected_path = paths[index]
        sep = ";" if option == 'Common data' else ","

        if self.engine == "polars":
            pl = _get_polars()
            df = pl.read_csv(
                selected_path,
                separator=sep,
                has_header=False,
                columns=[0],
                infer_schema_length=0,
                null_values=[],
                raise_if_empty=False,
            )
            if df.is_empty():
                return []
            col0 = df.columns[0]
            years = (
                df.select(
                    pl.col(col0)
                    .str.strip_chars()
                    .str.replace_all("'", "", literal=True)
                    .str.replace_all(" ", "", literal=True)
                    .cast(pl.Int64)
                )
                .to_series()
                .to_list()
            )
        else:
            try:
                df = pd.read_csv(
                    selected_path,
                    sep=sep,
                    header=None,
                    usecols=[0],
                    dtype=str,
                    keep_default_na=False,
                )
            except pd.errors.EmptyDataError:
                return []
            if df.empty:
                return []
            years = (
                df.iloc[:, 0]
                .str.strip()
                .str.replace("'", "", regex=False)
                .str.replace(" ", "", regex=False)
                .astype(int)
                .tolist()
            )

        unique_years = []
        last_value = None
        for year in years:
            if year != last_value:
                unique_years.append(year)
                last_value = year

        return unique_years

    def get_quantities(self) -> tuple[int, int, int, int, int]:
        # get_qtd
        with open('end.txt') as file:
            paths = [line.strip() for line in file]

        quantity_file_path = paths[5]

        with open(quantity_file_path) as quantity_file:
            first_line = quantity_file.readline().strip()
            values = first_line.split()

            if len(values) < 5:
                raise ValueError("Expected at least 5 values in the quantity file.")

            total_units = int(values[0])
            target_city = int(values[1])
            neighbor_a = int(values[2])
            neighbor_b = int(values[3])
            neighbor_c = int(values[4])

        return total_units, target_city, neighbor_a, neighbor_b, neighbor_c

    def normalize_data(self, matrix: list) -> list:
        """
        Function that receives a matrix of data and normalize this data
        """
        # normalizar dados
        if not matrix:
            return []

        num_columns = min(len(matrix[0]), 19)
        if num_columns == 0:
            return [[] for _ in matrix]

        numeric_rows = [[float(row[col]) for col in range(num_columns)] for row in matrix]

        if self.engine == "polars":
            pl = _get_polars()
            schema = [f"c{i}" for i in range(num_columns)]
            df = pl.DataFrame(numeric_rows, orient="row", schema=schema)
            norm_df = df.select([
                (((pl.col(c) - pl.col(c).min()) / (pl.col(c).max() - pl.col(c).min())) * 0.6 + 0.2).alias(c)
                for c in schema
            ])
            return [list(row) for row in norm_df.iter_rows()]

        df = pd.DataFrame(numeric_rows)
        col_min = df.min(axis=0)
        col_max = df.max(axis=0)
        norm_df = ((df - col_min) / (col_max - col_min)) * 0.6 + 0.2
        return norm_df.values.tolist()

    def get_coordinates(self) -> None:
        """
        This function retires the coordinates of the cities and write in a file
        """
        # get_coordinates
        coordinates = []
        temp_data = []

        # Read file paths from end.txt
        with open('end.txt') as file:
            paths = [line.strip() for line in file]

        city_files = [self.target, self.neighborA, self.neighborB, self.neighborC]

        for city_file in city_files:
            temp_data.clear()

            with open(city_file, newline='') as file:
                reader = csv.reader(file)
                for row in reader:
                    temp_data.append(row)

            # Keep only the first 10 lines, assuming coordinates are within that range
            temp_data = temp_data[:10]

            station = temp_data[0][0].split(':')[1].strip(" []'")
            latitude = temp_data[2][0].split(':')[1].strip(" []'")
            longitude = temp_data[3][0].split(':')[1].strip(" []'")
            altitude = temp_data[4][0].split(':')[1].strip(" []'")

            coordinates.extend([station, latitude, longitude, altitude])

        # Write coordinates to output file
        output_file_path = paths[6]
        with open(output_file_path, 'w') as output_file:
            for item in coordinates:
                output_file.write(f"{item}\n")

    def get_location_coordinates(self) -> str:
        """
        Get the path of the file with the coordinates
        """
        # get_local_cord
        with open('end.txt') as file:
            lines = file.readlines()
        path = lines[6].strip()
        return path

    def get_city_names(self):
        with open("Coordinates.txt", 'r') as file:
            lines = file.readlines()

        target_name = lines[0].strip()
        neighborA_name = lines[4].strip()
        neighborB_name = lines[8].strip()
        neighborC_name = lines[12].strip()
        return target_name, neighborA_name, neighborB_name, neighborC_name

    def get_file_path(self, option: str) -> str:
        """
        Receives a string with the option of choice and returns the path
        for the file of the selected city
        """
        # retorna_end
        with open('end.txt') as file:
            lines = file.readlines()

        if option == 'Target city':
            return lines[0].replace("\n", '')
        elif option == 'Neighbor A':
            return lines[1].replace("\n", '')
        elif option == 'Neighbor B':
            return lines[2].replace("\n", '')
        elif option == 'Neighbor C':
            return lines[3].replace("\n", '')
