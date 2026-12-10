from fastapi import FastAPI
from obox import IndexView, Obox

app = FastAPI()
obox = Obox()
app.include_router(obox.router)
app.add_api_route(
    "/", obox.index_view(IndexView), methods=["GET"], name="index", include_in_schema=False
)
