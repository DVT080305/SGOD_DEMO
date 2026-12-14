// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

contract ModelUpdateRegistry {
    enum RoundStatus {
        Unopened,
        Open,
        Finalized,
        Cancelled
    }

    struct RunConfig {
        address server;
        address[3] clients; // Index 0 -> Client 1, 1 -> Client 2, 2 -> Client 3
        uint256[3] expectedExamples;
        uint256 totalRounds;
        bytes32 initialModelHash;
        bytes32 schemaHash;
        bytes32 manifestHash;
        uint256 currentRound;
        bytes32 latestGlobalHash;
        bool exists;
    }

    struct UpdateRecord {
        uint8 protocolVersion;
        uint8 clientId;
        address sender;
        bytes32 inputHash;
        bytes32 outputHash;
        uint256 numExamples;
        bytes32 schemaHash;
        uint256 blockNumber;
        bool registered;
    }

    struct RoundState {
        RoundStatus status;
        bytes32 inputHash;
        bytes32 outputHash;
        uint8 registeredCount;
    }

    address public admin;
    mapping(address => bool) public authorizedServers;
    mapping(bytes32 => RunConfig) private runs;
    mapping(bytes32 => mapping(uint256 => RoundState)) private rounds;
    mapping(bytes32 => mapping(uint256 => mapping(uint8 => UpdateRecord))) private updates;

    event ServerAuthorized(address indexed server, bool allowed);
    event RunCreated(bytes32 indexed runKey, address indexed server, uint256 totalRounds);
    event RoundOpened(bytes32 indexed runKey, uint256 indexed round, bytes32 inputHash);
    event UpdateRegistered(
        bytes32 indexed runKey,
        uint256 indexed round,
        uint8 indexed clientId,
        address sender,
        bytes32 outputHash
    );
    event RoundFinalized(bytes32 indexed runKey, uint256 indexed round, bytes32 outputHash);
    event RoundCancelled(bytes32 indexed runKey, uint256 indexed round, string reason);

    modifier onlyAdmin() {
        require(msg.sender == admin, "Only admin");
        _;
    }

    modifier onlyRunServer(bytes32 runKey) {
        require(runs[runKey].exists, "Run does not exist");
        require(msg.sender == runs[runKey].server, "Only run server");
        _;
    }

    constructor() {
        admin = msg.sender;
    }

    function setServerAuthorization(address server, bool allowed) external onlyAdmin {
        require(server != address(0), "Invalid server address");
        authorizedServers[server] = allowed;
        emit ServerAuthorized(server, allowed);
    }

    function createRun(
        bytes32 runKey,
        address[3] calldata clients,
        uint256[3] calldata expectedExamples,
        uint256 totalRounds,
        bytes32 initialModelHash,
        bytes32 schemaHash,
        bytes32 manifestHash
    ) external {
        require(authorizedServers[msg.sender], "Server not authorized");
        require(!runs[runKey].exists, "Run already exists");
        require(totalRounds > 0, "Rounds must be > 0");
        require(
            clients[0] != address(0) &&
            clients[1] != address(0) &&
            clients[2] != address(0) &&
            clients[0] != clients[1] &&
            clients[0] != clients[2] &&
            clients[1] != clients[2],
            "Clients must be 3 distinct non-zero addresses"
        );
        require(
            expectedExamples[0] > 0 && expectedExamples[1] > 0 && expectedExamples[2] > 0,
            "Sample counts must be > 0"
        );

        runs[runKey] = RunConfig({
            server: msg.sender,
            clients: clients,
            expectedExamples: expectedExamples,
            totalRounds: totalRounds,
            initialModelHash: initialModelHash,
            schemaHash: schemaHash,
            manifestHash: manifestHash,
            currentRound: 0,
            latestGlobalHash: initialModelHash,
            exists: true
        });

        emit RunCreated(runKey, msg.sender, totalRounds);
    }

    function openRound(bytes32 runKey, uint256 round, bytes32 inputHash) external onlyRunServer(runKey) {
        RunConfig storage run = runs[runKey];
        require(round == run.currentRound + 1 && round <= run.totalRounds, "Invalid round sequence");
        require(rounds[runKey][round].status == RoundStatus.Unopened, "Round already used");
        require(inputHash == run.latestGlobalHash, "Input hash mismatch with previous global state");

        rounds[runKey][round] = RoundState({
            status: RoundStatus.Open,
            inputHash: inputHash,
            outputHash: bytes32(0),
            registeredCount: 0
        });
        run.currentRound = round;

        emit RoundOpened(runKey, round, inputHash);
    }

    function registerUpdate(
        uint8 protocolVersion,
        bytes32 runKey,
        uint256 round,
        bytes32 inputHash,
        bytes32 outputHash,
        uint256 numExamples,
        bytes32 schemaHash
    ) external {
        require(protocolVersion == 1, "Unsupported protocol version");
        RunConfig storage run = runs[runKey];
        require(run.exists, "Run does not exist");

        RoundState storage rnd = rounds[runKey][round];
        require(rnd.status == RoundStatus.Open, "Round is not open");

        uint8 clientId = _resolveClientId(run, msg.sender);
        require(clientId >= 1 && clientId <= 3, "Sender is not an assigned client");
        require(!updates[runKey][round][clientId].registered, "Client already registered in this round");

        require(inputHash == rnd.inputHash, "Input hash mismatch");
        require(outputHash != bytes32(0) && outputHash != inputHash, "Invalid output hash");
        require(numExamples == run.expectedExamples[clientId - 1], "Sample count mismatch");
        require(schemaHash == run.schemaHash, "Schema hash mismatch");

        updates[runKey][round][clientId] = UpdateRecord({
            protocolVersion: protocolVersion,
            clientId: clientId,
            sender: msg.sender,
            inputHash: inputHash,
            outputHash: outputHash,
            numExamples: numExamples,
            schemaHash: schemaHash,
            blockNumber: block.number,
            registered: true
        });
        rnd.registeredCount += 1;

        emit UpdateRegistered(runKey, round, clientId, msg.sender, outputHash);
    }

    function finalizeRound(
        bytes32 runKey,
        uint256 round,
        bytes32 globalOutputHash,
        bytes32[3] calldata expectedClientOutputHashes
    ) external onlyRunServer(runKey) {
        RoundState storage rnd = rounds[runKey][round];
        require(rnd.status == RoundStatus.Open, "Round is not open");
        require(rnd.registeredCount == 3, "Requires all 3 client updates");
        require(globalOutputHash != bytes32(0), "Invalid global output hash");

        for (uint8 i = 1; i <= 3; i++) {
            UpdateRecord storage rec = updates[runKey][round][i];
            require(rec.registered, "Missing client record");
            require(rec.outputHash == expectedClientOutputHashes[i - 1], "Client hash mismatch on finalize");
        }

        rnd.status = RoundStatus.Finalized;
        rnd.outputHash = globalOutputHash;
        runs[runKey].latestGlobalHash = globalOutputHash;

        emit RoundFinalized(runKey, round, globalOutputHash);
    }

    function cancelRound(bytes32 runKey, uint256 round, string calldata reason) external onlyRunServer(runKey) {
        RoundState storage rnd = rounds[runKey][round];
        require(rnd.status == RoundStatus.Open, "Round is not open");
        rnd.status = RoundStatus.Cancelled;
        emit RoundCancelled(runKey, round, reason);
    }

    function getRoundState(bytes32 runKey, uint256 round)
        external
        view
        returns (RoundStatus status, bytes32 inputHash, bytes32 outputHash, uint8 registeredCount)
    {
        RoundState storage rnd = rounds[runKey][round];
        return (rnd.status, rnd.inputHash, rnd.outputHash, rnd.registeredCount);
    }

    function getUpdate(bytes32 runKey, uint256 round, uint8 clientId)
        external
        view
        returns (UpdateRecord memory)
    {
        return updates[runKey][round][clientId];
    }

    function _resolveClientId(RunConfig storage run, address sender) internal view returns (uint8) {
        if (sender == run.clients[0]) return 1;
        if (sender == run.clients[1]) return 2;
        if (sender == run.clients[2]) return 3;
        return 0;
    }
}