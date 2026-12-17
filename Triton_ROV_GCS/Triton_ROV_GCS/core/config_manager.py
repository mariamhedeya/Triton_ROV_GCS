
import shutil
import yaml
from pathlib import Path


class ConfigManager:

    def __init__(self, config_directory="config"):
        self.config_directory = Path(config_directory)

    def load(self, filename):

        file_path = self.config_directory / filename

        if not file_path.exists():
            raise FileNotFoundError(
                f"Configuration not found: {file_path}"
            )

        with open(file_path, "r", encoding="utf-8") as file:
            data = yaml.safe_load(file)

        if not isinstance(data, dict):
            raise ValueError(
                f"Invalid YAML configuration: {filename}"
            )

        return data

    def save(self, filename, data, header=None):

        self.config_directory.mkdir(
            parents=True,
            exist_ok=True
        )

        file_path = self.config_directory / filename

        with open(file_path, "w", encoding="utf-8") as file:

            if header:
                for line in header.splitlines():
                    file.write(f"# {line}\n")

                file.write("\n")

            yaml.safe_dump(
                data,
                file,
                sort_keys=False
            )

    def backup(self, filename):
        """Copy <file> to <file>.bak. Returns the backup path, or None."""

        file_path = self.config_directory / filename

        if not file_path.exists():
            return None

        backup_path = file_path.with_name(file_path.name + ".bak")
        shutil.copyfile(file_path, backup_path)

        return backup_path
