            ("GET", BASES, self.list_bases),
            ("GET", r"/dltemp/.+", self.download_csv),
    def list_bases(self, body: Any) -> httpx.Response:
        return httpx.Response(200, json={"list": self.bases})

    def download_csv(self, body: Any) -> httpx.Response:
        return httpx.Response(200, content=self.csv())

        decoy = {
            "id": "job-other",
            "job": "meta-sync",
            "status": "failed",
            "result": dict[str, Any](),
        }