"""A publisher for the fake blog service in tests/fake_service.py, built on the destination base (0.7 P3). It is the
shape a Ghost or WordPress publisher takes: create, change, take_down and upload_image, each one or two API calls."""
from dockitchen.publishers.service import Remote, ServiceDestination


class FakeBlog(ServiceDestination):
    name = "fakeblog"
    service = "Fake Blog"
    secret_required = True
    secret_help = "the name of the key that holds the blog's token"
    CONTRACT_SETTINGS = {"url": "https://blog.example.com/", "secret": "PUBLISH_FAKEBLOG"}

    def create(self, client, post, settings):
        return self._remote(client.json("POST", "api/posts", self._body(post)))

    def change(self, client, record, post, settings):
        return self._remote(client.json("PUT", f"api/posts/{record['id']}", self._body(post)))

    def take_down(self, client, record, settings):
        return self._remote(client.json("POST", f"api/posts/{record['id']}/unpublish"))

    def upload_image(self, client, path, data, content_type, settings):
        return client.upload("api/images", path.name, data, content_type)["url"]

    @staticmethod
    def _body(post):
        return {"title": post.title, "slug": post.slug, "html": post.body_html, "tags": post.tags,
                "status": "draft" if post.draft else "published"}

    @staticmethod
    def _remote(data):
        return Remote(id=str(data["id"]), url=data.get("url", ""), draft_url=data.get("edit_url", ""),
                      status=data.get("status", ""))


DESTINATION = FakeBlog
