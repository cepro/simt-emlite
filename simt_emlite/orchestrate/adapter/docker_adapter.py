import time
from typing import List

import docker
from simt_emlite.orchestrate.adapter.base_adapter import BaseAdapter
from simt_emlite.orchestrate.adapter.container import (
    Container,
    ContainerEnvironment,
    ContainerState,
)
from simt_emlite.util.logging import get_logger

logger = get_logger(__name__, __file__)

DOCKER_STATUS = {
    ContainerState.STARTED: "running",
    ContainerState.STOPPED: "exited",
    ContainerState.STOPPING: "stopping",
    ContainerState.STARTING: "starting",
    ContainerState.REMOVING: "removing",
    ContainerState.CREATED: "created",
}

CONTAINER_STATUS = {
    "running": ContainerState.STARTED,
    "exited": ContainerState.STOPPED,
    "stopping": ContainerState.STOPPING,
    "starting": ContainerState.STARTING,
    "removing": ContainerState.REMOVING,
    "created": ContainerState.CREATED,
}


class DockerAdapter(BaseAdapter):
    def __init__(self, image: str) -> None:
        super().__init__()

        self.docker_client = docker.from_env()  # type: ignore [attr-defined]
        self.image = image

    def list(
        self,
        metadata_filter: tuple[str, str] | None = None,
        status_filter: ContainerState | None = None,
    ) -> List[Container]:
        filters = {"ancestor": "simt-emlite"}

        if metadata_filter is not None:
            filters["label"] = f"{metadata_filter[0]}={metadata_filter[1]}"

        if status_filter is not None:
            filters["status"] = DOCKER_STATUS[status_filter]

        docker_containers = self.docker_client.containers.list(
            all=True,
            filters=filters,
        )

        return list(
            map(
                lambda c: Container(
                    id=c.id[0:12],  # shortened form
                    name=c.name,
                    image=c.image.tags[0],
                    port=50051,
                    status=CONTAINER_STATUS[c.status],
                    container_environment=ContainerEnvironment.DOCKER,
                    metadata=c.labels,
                ),
                docker_containers,
            )
        )

    def create(
        self,
        cmd: str,
        meter_id: str,
        serial: str,
        ip_address: str,
        # the following currently unused in this adapter
        port: int | None = None,
        additional_internal_port: int | None = None,
        skip_confirm=False,
        use_cert_auth=True,
    ) -> str:
        mediator_name = f"mediator-{serial}"
        container = self.docker_client.containers.run(
            self.image,
            name=mediator_name,
            command=cmd,
            environment=self._env_vars(ip_address, use_cert_auth=use_cert_auth),
            network_mode="host",
            restart_policy={"Name": "always"},
            # use ports if switching from host mode to a separate network
            # ports={"50051/tcp": None},
            labels=self._metadata(meter_id, ip_address),
            detach=True,
        )
        return container.id

    def start(self, id: str) -> None:
        container = self.docker_client.containers.get(id)
        container.start()

    def stop(self, id: str) -> None:
        container = self.docker_client.containers.get(id)
        # stop is slow - 15 sec timeout before sending SIGINT
        # killing causes an immediate stop and this is fine for mediators
        container.kill()

    def destroy(self, id: str, force: bool = True) -> None:
        container = self.docker_client.containers.get(id)
        container.kill()
        time.sleep(5)
        container.remove(force=force)

    def mediator_address(self, meter_id: str, serial: str) -> str:
        # return "172.19.0.4:50051"
        # return f"mediator-{serial}:50051"

        # host mode so only one mediator at a time and it listens on default:
        return "0.0.0.0:50051"
