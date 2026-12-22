import logging.config
import os
import socket
import threading
import time

from flask import Flask, make_response
from flask_socketio import SocketIO

from common import *
from mssql import *
from mysql import *
from postgres import *

level = logging.DEBUG
log_filename = "/dev/stdout/" #"proxy.log"

#format="{asctime} - {levelname} - {message}",
logging.basicConfig(level=level, style="{", 
                    format="{asctime} [{levelname}] [{module}.{funcName}] {message}",
                    datefmt="%Y-%m-%d %H:%M",
                    filename=log_filename)


logger = logging.getLogger(__name__)


app = Flask(__name__)
socketio = SocketIO(app, cors_allowed_origins='*',async_mode='gevent')

@app.route("/")
def main():
    with open('static/main.html', 'r') as f:
        tpl = f.read()
    response = make_response(tpl)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


class SQL:
    @staticmethod
    def init(dbms):
        if dbms in [DBMS.MYSQL, DBMS.MARIADB] : return Mysql()
        elif dbms == DBMS.POSTGRES : return Postgres()
        elif dbms == DBMS.MSSQL : return Mssql()
        else : return None

class Proxy:

    def __init__(self, dbms, client, server_host, server_port):
        self.dbms = dbms
        self.conn_client = client
        self.conn_server = None
        self.connection_state = ConnectionState.WAIT_HANDSHAKE
        
        t = threading.Thread(target=self.listen_server,args=[server_host, server_port])
        t.start()

        time.sleep(0.1)

        t = threading.Thread(target=self.listen_client,args=[])
        t.start()

    def send_message(self, res):
        if res.connection:
            #logger.debug(f"emit {res.connection}")
            socketio.emit('connection', {'timestamp': time.time(), 'dbms': self.dbms, 'connection': res.connection})

        if res.query:
            query = res.query
            pretty_query = Utils.clean_query(query)
            socketio.emit('query', {'timestamp': time.time(), 'query': query, 'pretty_query': pretty_query})

        if res.parameters:
            socketio.emit('parameters', {'timestamp': time.time(), 'parameters': res.parameters})

        if res.cols:
            socketio.emit('results', {'timestamp': time.time(), 'result': {'cols': res.cols, 'rows': res.rows, 'nb_rows': res.nb_rows}})

        if res.error:
            socketio.emit('error', {'timestamp': time.time(), 'error': res.error})

        if res.parse_error:
            socketio.emit('parse_error', {'timestamp': time.time(), 'parse_error': res.parse_error})



    def listen_client(self):

        while True:
            data = self.conn_client.recv(65535)
            if not data:
                break

            p = SQL.init(self.dbms)

            try:
                packet_type, payload_length = p.parse_header(data, self.connection_state)
                logger.debug(f"\n\n\n______________________________\n______________________________")
                logger.debug(f"packet_type {packet_type} payload_length {payload_length} len {len(data)}")

                if packet_type == Mssql.PacketType.PACKET_SMP and len(data) == 16:
                    logger.debug(f"SMP packet, ignored")
                else:
                    p.parse_packet(data, packet_type)
                    res = p.result

            except Exception as e:
                logger.debug(f"listen_client Exception : {e}")
                logger.debug(f"pkt=\n{Utils.print_hex(data)}")
                res = Result(parse_error=str(e))

            try:
                self.send_message(res)

                if p.connection_state:
                    self.connection_state = p.connection_state

                self.conn_server.sendall(data)

            except OSError:
                logger.debug("Client socket forwarding failed")
                break

        socketio.emit('status', {'client': 'disconnected'})
        self.conn_client.close()


    def listen_server(self, server_host, server_port):
        logger.info("Server listener running")

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            
            s.connect((server_host, server_port))
            self.conn_server = s

            socketio.emit('status', {'server': 'connected'})

            while True:
                data = s.recv(65535)
                if not data:
                    break

                p = SQL.init(self.dbms)

                try:
                    packet_type, payload_length = p.parse_header(data, self.connection_state)
                    logger.debug(f"\n\n\n______________________________\n______________________________")
                    logger.debug(f"packet_type {packet_type} payload_length {payload_length} len {len(data)}")

                    if packet_type == Mssql.PacketType.PACKET_SMP and len(data) == 16:
                        logger.debug(f"SMP packet, ignored")
                    else:
                        p.parse_packet(data, packet_type)
                        res = p.result


                except Exception as e:
                    logger.debug(f"listen_server Exception : {e}")
                    logger.debug(f"pkt=\n{Utils.print_hex(data)}")
                    res = Result(parse_error=str(e))


                try:
                    self.send_message(res)

                    if p.connection_state:
                        self.connection_state = p.connection_state

                    self.conn_client.sendall(data)

                except OSError:
                    logger.debug("Client socket forwarding failed")
                    break


            socketio.emit('status', {'server': 'disconnected'})



def main_loop(dbms, server_host, server_port, listening_port):

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

    #Avoid "Address already in use" in dev
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR,1) 

    server.bind(('0.0.0.0', listening_port))
    server.listen(1)

    while True:
        client, client_address = server.accept()

        logger.info(f"Client connected: {client_address}")
        socketio.emit('status', {'client': 'connected'})

        Proxy(dbms, client, server_host, server_port)


if not os.getenv('DB_TYPE'):
    logger.debug("Please set DB_TYPE")
    raise ValueError("Missing DB_TYPE parameter")

if not os.getenv('PROXY_PORT'):
    logger.debug("Please set PROXY_PORT")
    raise ValueError("Missing PROXY_PORT parameter")

if not os.getenv('DB_HOST'):
    logger.debug("Please set DB_HOST")
    raise ValueError("Missing DB_HOST parameter")

if not os.getenv('DB_PORT'):
    logger.debug("Please set DB_PORT")
    raise ValueError("Missing DB_PORT parameter")

dbms = os.getenv('DB_TYPE')
listening_port = int(os.getenv('PROXY_PORT'))
server_host = os.getenv('DB_HOST')
server_port = int(os.getenv('DB_PORT'))

logger.debug(f"Args - DB_TYPE={dbms}, PROXY_PORT={listening_port}, DB_HOST={server_host}, DB_PORT={server_port}")

t = threading.Thread(target=main_loop,args=[dbms, server_host, server_port, listening_port])
t.start()

