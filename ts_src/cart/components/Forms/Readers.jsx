import Button from "../components/Button/Button.jsx";
import Group from "../components/Group/Group.jsx";
import ReaderIcon from "../components/Icon/reader/ReaderIcon.jsx";
import Section from "../components/Section/Section.jsx";
import Text from "../components/Text/Text.jsx";

const Readers = ({readers, selectedReaderId, onSelectReader, loading, error, disabled}) => {
  const selectedReader = readers.find((reader) => reader.id === selectedReaderId);
  const displayedReaders = selectedReader ? [selectedReader] : readers;

  return (
    <Group direction="column" spacing={0}>
      <Section position="first">
        <Text size={16} color="dark">Terminal readers</Text>
      </Section>
      {loading && (
        <Section position="middle">
          <Text size={12} color="darkGrey">Loading readers...</Text>
        </Section>
      )}
      {error && (
        <Section position="middle">
          <Text size={12} color="darkGrey">{error}</Text>
        </Section>
      )}
      {!loading && !error && readers.length === 0 && (
        <Section position="middle">
          <Text size={12} color="darkGrey">No readers available. Cash only.</Text>
        </Section>
      )}
      {displayedReaders.map((reader, index) => {
        const online = reader.status === "online";
        const selected = reader.id === selectedReaderId;
        return (
          <Section key={reader.id} position={index === displayedReaders.length - 1 ? "last" : "middle"}>
            <Group direction="row" alignment={{justifyContent: "space-between", alignItems: "center"}}>
              <Group direction="row">
                <ReaderIcon />
                <Group direction="column">
                  <Text size={14} color="dark">{reader.label || reader.id}</Text>
                  <Text size={11} color="darkGrey">{online ? "Online" : "Offline"}</Text>
                </Group>
              </Group>
              <Button
                disabled={!online || disabled}
                color={selected ? "primary" : "white"}
                onClick={() => onSelectReader(reader.id)}
              >
                <Text size={14} color={selected ? "white" : "darkGrey"}>
                  {selected ? "Selected" : online ? "Select" : "Offline"}
                </Text>
              </Button>
            </Group>
          </Section>
        );
      })}
    </Group>
  );
};

export default Readers;
