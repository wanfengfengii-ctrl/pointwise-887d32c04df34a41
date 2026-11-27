import argparse

from desk.service import DeskHTTPHandler, serve_desk
from local_http import running
from screen.service import serve_screen


class BoothHandler(DeskHTTPHandler):
    def route(self, method, path, data):
        if method == 'GET' and path == '/health':
            return 200, {'status': 'ready'}
        return super().route(method, path, data)


def main():
    parser = argparse.ArgumentParser(description='Start the local caption desk and its screen')
    parser.add_argument('--host', choices=['127.0.0.1'], default='127.0.0.1')
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--desk-db', default='desk.sqlite')
    parser.add_argument('--screen-db', default='screen.sqlite')
    args = parser.parse_args()
    with running(serve_screen(args.screen_db)) as screen:
        with serve_desk(args.desk_db, screen.url, args.port) as desk:
            desk.RequestHandlerClass = BoothHandler
            desk.serve_forever()


if __name__ == '__main__':
    main()
