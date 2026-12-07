from obox import ModelResource, ModelView

from .models import Document


class DocumentResource(ModelResource[Document]):
    history = ["title", "file_ids"]

    def scope(self):
        return () if self.ctx.user.is_superuser else self.model.title != "restricted"


class DocumentView(ModelView[Document]):
    resource = DocumentResource
    views = ["list", "read", "create", "update", "delete"]
    apis = ["read", "create", "update", "delete", "query", "history"]
