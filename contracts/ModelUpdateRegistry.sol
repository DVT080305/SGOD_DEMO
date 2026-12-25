// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.30;

/// @notice Training run registration and ordered opening of training rounds.
/// @dev The server computes and verifies FedAvg off-chain; this contract records its declared hash.
contract ModelUpdateRegistry {
    uint256 public constant PROTOCOL_VERSION = 1;
    address public immutable admin;
    mapping(address => bool) public allowedServers;

    // Similar to a request DTO in Java. Array position i represents client ID i+1.
    struct RunConfig {
        uint32 totalRounds;
        bytes32 initialModelHash;
        bytes32 schemaHash;
        bytes32 manifestHash;
        address[3] clients;
        uint256[3] numExamples;
    }

    struct Run {
        bool exists;
        address server;
        RunConfig config;
    }

    mapping(bytes32 => Run) private runs;

    enum RoundStatus { NotOpened, Open, Finalized, Cancelled }

    struct Round {
        RoundStatus status;
        bytes32 inputModelHash;
        bytes32 outputModelHash;
    }

    mapping(bytes32 => mapping(uint32 => Round)) private rounds;
    mapping(bytes32 => uint32) public lastOpenedRound;
    mapping(bytes32 => mapping(uint32 => bytes32)) public cancellationReason;

    struct Update {
        bool exists;
        address sender;
        bytes32 inputModelHash;
        bytes32 outputModelHash;
        bytes32 schemaHash;
        uint256 numExamples;
    }

    struct UpdatePayload {
        bytes32 inputModelHash;
        bytes32 outputModelHash;
        bytes32 schemaHash;
        uint256 numExamples;
    }

    mapping(bytes32 => mapping(uint32 => mapping(uint8 => Update))) private updates;
    mapping(bytes32 => mapping(uint32 => uint8)) public committedUpdateCount;

    error InvalidCancellationReason();
    error MissingClientUpdates();
    error InvalidGlobalHash();
    error RoundNotOpen();
    error UpdateAlreadyCommitted();
    error UnknownUpdate();
    error SchemaMismatch();
    error SampleCountMismatch();
    error InvalidOutputHash();
    error Unauthorized();
    error ZeroAddress();
    error InvalidRunConfig();
    error InvalidClient(uint8 clientId);
    error RunAlreadyExists(bytes32 runKey);
    error UnknownRun(bytes32 runKey);
    error InvalidRound();
    error RoundAlreadyOpened();
    error WrongRoundOrder();
    error PreviousRoundNotFinalized();
    error InputModelMismatch();
    error UnknownRound();

    event ServerPermissionChanged(address indexed server, bool allowed);
    event RunCreated(bytes32 indexed runKey, address indexed server, uint32 totalRounds);
    event RoundOpened(bytes32 indexed runKey, uint32 indexed roundNumber, bytes32 inputModelHash);

    event UpdateCommitted(bytes32 indexed runKey, uint32 indexed roundNumber,
                          uint8 indexed clientId, address sender, bytes32 outputModelHash);

    event RoundFinalized(bytes32 indexed runKey, uint32 indexed roundNumber, bytes32 outputModelHash);

    event RoundCancelled(bytes32 indexed runKey, uint32 indexed roundNumber, bytes32 reasonCode);

    constructor(address initialServer) {
        if (initialServer == address(0)) revert ZeroAddress();
        admin = msg.sender;
        allowedServers[initialServer] = true;
        emit ServerPermissionChanged(initialServer, true);
    }

    /// @notice Admin grants or revokes server write permissions.
    function setServerAllowed(address server, bool allowed) external {
        if (msg.sender != admin) revert Unauthorized();
        if (server == address(0)) revert ZeroAddress();
        allowedServers[server] = allowed;
        emit ServerPermissionChanged(server, allowed);
    }

    /// @notice Register a run once; its model/data settings and client list cannot be changed.
    /// @param runKey SHA-256 of the UTF-8 run ID, calculated by the calling application.
    function createRun(bytes32 runKey, RunConfig calldata config) external {
        if (!allowedServers[msg.sender]) revert Unauthorized();
        if (runs[runKey].exists) revert RunAlreadyExists(runKey);
        if (
            runKey == bytes32(0) ||
            config.totalRounds == 0 ||
            config.initialModelHash == bytes32(0) ||
            config.schemaHash == bytes32(0) ||
            config.manifestHash == bytes32(0)
        ) revert InvalidRunConfig();

        for (uint8 i = 0; i < 3; i++) {
            address client = config.clients[i];
            if (
                client == address(0) ||
                client == msg.sender ||
                client == admin ||
                config.numExamples[i] == 0
            ) revert InvalidClient(i + 1);
            for (uint8 j = 0; j < i; j++) {
                if (client == config.clients[j]) revert InvalidClient(i + 1);
            }
        }

        runs[runKey] = Run({exists: true, server: msg.sender, config: config});
        emit RunCreated(runKey, msg.sender, config.totalRounds);
    }

    /// @notice Open the next round after its input model is committed by the owning server.
    function openRound(bytes32 runKey, uint32 roundNumber, bytes32 inputModelHash) external {
        Run storage run = runs[runKey];
        if (!run.exists) revert UnknownRun(runKey);
        if (!allowedServers[msg.sender] || msg.sender != run.server) revert Unauthorized();
        if (roundNumber == 0 || roundNumber > run.config.totalRounds) revert InvalidRound();
        if (rounds[runKey][roundNumber].status != RoundStatus.NotOpened) revert RoundAlreadyOpened();

        uint32 previous = lastOpenedRound[runKey];
        if (uint256(roundNumber) != uint256(previous) + 1) revert WrongRoundOrder();
        bytes32 expectedInput = run.config.initialModelHash;
        if (previous != 0) {
            Round storage prior = rounds[runKey][previous];
            if (prior.status != RoundStatus.Finalized) revert PreviousRoundNotFinalized();
            expectedInput = prior.outputModelHash;
        }
        if (inputModelHash == bytes32(0) || inputModelHash != expectedInput) revert InputModelMismatch();

        rounds[runKey][roundNumber] = Round({
            status: RoundStatus.Open,
            inputModelHash: inputModelHash,
            outputModelHash: bytes32(0)
        });
        lastOpenedRound[runKey] = roundNumber;
        emit RoundOpened(runKey, roundNumber, inputModelHash);
    }

    /// @notice Bind one update to the client account signing the transaction.
    function commitUpdate(bytes32 runKey, uint32 roundNumber, UpdatePayload calldata payload) external {
        Run storage run = runs[runKey];
        if (!run.exists) revert UnknownRun(runKey);
        uint8 clientId = _clientId(run, msg.sender);
        if (clientId == 0) revert Unauthorized();
        if (roundNumber == 0 || roundNumber > run.config.totalRounds) revert InvalidRound();
        Round storage current = rounds[runKey][roundNumber];
        if (current.status != RoundStatus.Open) revert RoundNotOpen();
        if (updates[runKey][roundNumber][clientId].exists) revert UpdateAlreadyCommitted();
        if (payload.inputModelHash != current.inputModelHash) revert InputModelMismatch();
        if (payload.schemaHash != run.config.schemaHash) revert SchemaMismatch();
        if (payload.numExamples != run.config.numExamples[clientId - 1]) revert SampleCountMismatch();
        if (payload.outputModelHash == bytes32(0) || payload.outputModelHash == payload.inputModelHash)
            revert InvalidOutputHash();

        updates[runKey][roundNumber][clientId] = Update({
            exists: true, sender: msg.sender,
            inputModelHash: payload.inputModelHash,
            outputModelHash: payload.outputModelHash,
            schemaHash: payload.schemaHash,
            numExamples: payload.numExamples
        });
        committedUpdateCount[runKey][roundNumber] += 1;
        emit UpdateCommitted(runKey, roundNumber, clientId, msg.sender, payload.outputModelHash);
    }

    /// @notice Seal the server-declared global model hash after all three clients committed.
    /// @dev This validates commitments and permissions, not the off-chain FedAvg calculation.
    function finalizeRound(bytes32 runKey, uint32 roundNumber, bytes32 outputModelHash) external {
        Run storage run = runs[runKey];
        if (!run.exists) revert UnknownRun(runKey);
        if (!allowedServers[msg.sender] || msg.sender != run.server) revert Unauthorized();
        if (roundNumber == 0 || roundNumber > run.config.totalRounds) revert InvalidRound();
        Round storage current = rounds[runKey][roundNumber];
        if (current.status != RoundStatus.Open) revert RoundNotOpen();
        if (committedUpdateCount[runKey][roundNumber] != 3) revert MissingClientUpdates();
        for (uint8 clientId = 1; clientId <= 3; clientId++) {
            if (!updates[runKey][roundNumber][clientId].exists) revert MissingClientUpdates();
        }
        if (outputModelHash == bytes32(0)) revert InvalidGlobalHash();
        // An average may legitimately equal the input model; only a zero hash is rejected.
        current.outputModelHash = outputModelHash;
        current.status = RoundStatus.Finalized;
        emit RoundFinalized(runKey, roundNumber, outputModelHash);
    }

    /// @notice Abort an open round while preserving any commitments as audit evidence.
    /// @dev A cancelled run cannot advance; the application must start a new run ID.
    function cancelRound(bytes32 runKey, uint32 roundNumber, bytes32 reasonCode) external {
        Run storage run = runs[runKey];
        if (!run.exists) revert UnknownRun(runKey);
        if (!allowedServers[msg.sender] || msg.sender != run.server) revert Unauthorized();
        if (roundNumber == 0 || roundNumber > run.config.totalRounds) revert InvalidRound();
        Round storage current = rounds[runKey][roundNumber];
        if (current.status != RoundStatus.Open) revert RoundNotOpen();
        if (reasonCode == bytes32(0)) revert InvalidCancellationReason();
        cancellationReason[runKey][roundNumber] = reasonCode;
        current.status = RoundStatus.Cancelled;
        emit RoundCancelled(runKey, roundNumber, reasonCode);
    }

    /// @notice Read a client's immutable commitment; weights remain outside the chain.
    function getUpdate(bytes32 runKey, uint32 roundNumber, uint8 clientId) external view returns (Update memory) {
        if (!runs[runKey].exists) revert UnknownRun(runKey);
        if (clientId == 0 || clientId > 3) revert InvalidClient(clientId);
        Update storage update = updates[runKey][roundNumber][clientId];
        if (!update.exists) revert UnknownUpdate();
        return update;
    }

    function _clientId(Run storage run, address account) private view returns (uint8) {
        for (uint8 i = 0; i < 3; i++) {
            if (run.config.clients[i] == account) return i + 1;
        }
        return 0;
    }

    /// @notice Read an opened round; status 1 means Open, output is zero until finalized.
    function getRound(bytes32 runKey, uint32 roundNumber) external view returns (Round memory) {
        if (!runs[runKey].exists) revert UnknownRun(runKey);
        if (rounds[runKey][roundNumber].status == RoundStatus.NotOpened) revert UnknownRound();
        return rounds[runKey][roundNumber];
    }

    /// @notice Read the registered server, three clients, counts and initial hashes.
    function getRun(bytes32 runKey) external view returns (Run memory) {
        if (!runs[runKey].exists) revert UnknownRun(runKey);
        return runs[runKey];
    }

    /// @notice Resolve an account to client ID 1..3; zero means not registered for this run.
    function getClientId(bytes32 runKey, address account) external view returns (uint8) {
        if (!runs[runKey].exists) revert UnknownRun(runKey);
        return _clientId(runs[runKey], account);
    }
}
