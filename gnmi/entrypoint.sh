#!/bin/sh
set -e
# Como no lab8: gera os stubs gNMI (gnmi/gnmi_pb2.py ...) a partir dos .proto, ao arrancar o contentor
python -m grpc_tools.protoc -I ./proto --python_out=. --grpc_python_out=. ./proto/gnmi/gnmi.proto ./proto/gnmi_ext/gnmi_ext.proto
exec "$@"