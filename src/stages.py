from enum import StrEnum


class DownloadStage(StrEnum):
    INITIALIZE = "initialize"
    RESOLVE_RESOURCE = "resolve_resource"
    PROCESS = "process"
    VERIFY = "verify"
    CLEANUP = "cleanup"
    FETCHING_INFO = "fetching_info"
    INFO_READY = "info_ready"
    DOWNLOADING = "downloading"
    UPLOADING = "uploading"
    MERGING = "merging"
    FINISHED = "finished"
