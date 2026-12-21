import sys


class RejectBuilder:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "search.catalog.build.identity":
            raise RuntimeError("packaged_digest_code_must_not_execute")


sys.meta_path.insert(0, RejectBuilder())
