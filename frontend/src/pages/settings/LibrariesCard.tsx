import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Badge, Button, Card, Group, Stack, Text, TextInput, Title } from "@mantine/core";
import { api, type LibraryInfo } from "../../api/client";
import ErrorAlert from "../../components/ErrorAlert";
import { formatBytes } from "../../format";

export default function LibrariesCard() {
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const libraries = useQuery({
    queryKey: ["libraries"],
    queryFn: async () => (await api.listLibraries()).data,
  });
  const add = useMutation({
    mutationFn: () => api.createLibrary({ name, path }),
    onSuccess: () => {
      setName("");
      setPath("");
    },
  });
  const remove = useMutation({ mutationFn: (library: LibraryInfo) => api.deleteLibrary(library.id) });

  function confirmRemove(library: LibraryInfo) {
    if (
      window.confirm(
        `Remove library ${library.name}? Optimizerr forgets which of its files are finished. Nothing on disk is deleted.`,
      )
    ) {
      remove.mutate(library);
    }
  }

  return (
    <Card withBorder>
      <Stack gap="sm">
        <div>
          <Title order={3} size="h4">
            Libraries
          </Title>
          <Text size="sm" c="dimmed">
            Folders on the server to optimize, for example /media/Movies in Docker. The name becomes the folder in the
            output directory.
          </Text>
        </div>
        <Group align="flex-end">
          <TextInput
            label="Library name"
            style={{ flex: "1 1 200px" }}
            placeholder="Movies"
            value={name}
            onChange={(event) => setName(event.currentTarget.value)}
          />
          <TextInput
            label="Library path"
            style={{ flex: "3 1 280px" }}
            placeholder="/media/Movies"
            value={path}
            onChange={(event) => setPath(event.currentTarget.value)}
          />
          <Button onClick={() => add.mutate()} loading={add.isPending}>
            Add library
          </Button>
        </Group>
        <ErrorAlert error={libraries.error ?? add.error ?? remove.error} />
        {libraries.data?.map((library) => (
          <Group key={library.id} justify="space-between" data-testid={`library-${library.id}`}>
            <div>
              <Group gap="xs">
                <Text fw={600}>{library.name}</Text>
                {!library.available && <Badge color="red">Missing or empty</Badge>}
              </Group>
              <Text size="sm" c="dimmed" className="path">
                {library.path}
              </Text>
              <Text size="sm" c="dimmed">
                {library.video_count.toLocaleString()} videos in {library.folder_count.toLocaleString()} folders,{" "}
                {formatBytes(library.size_bytes)}
              </Text>
            </div>
            <Button size="xs" variant="light" color="red" onClick={() => confirmRemove(library)}>
              Remove
            </Button>
          </Group>
        ))}
      </Stack>
    </Card>
  );
}
