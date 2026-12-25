// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import { Script } from "forge-std/Script.sol";
import { console2 } from "forge-std/console2.sol";

import { MockUSDC } from "../test/mocks/MockUSDC.sol";
import { LiquidityVault } from "../src/LiquidityVault.sol";
import { IntentManager } from "../src/IntentManager.sol";
import { RiskOracle } from "../src/RiskOracle.sol";

/// @notice Deploys the protocol. The risk nodes come from NODE_1_ADDRESS to NODE_4_ADDRESS, the
/// quorum from QUORUM.
contract DeployRiskLayer is Script {
    uint256 public constant DEFAULT_QUORUM = 3;

    error MissingEnvironmentVariable(string name);
    error ZeroNodeAddress(string name);
    error DuplicateNodeAddress(string name, string otherName);
    error QuorumOutOfRange(uint256 quorum);

    /// @notice Deploys and wires all contracts. Needs DEPLOYER_PRIVATE_KEY and the node addresses.
    function run() external {
        uint256 deployerKey = vm.envUint("DEPLOYER_PRIVATE_KEY");
        (address[4] memory nodes, uint8 quorum) = readConfig();

        vm.startBroadcast(deployerKey);

        MockUSDC token = new MockUSDC();
        LiquidityVault vault = new LiquidityVault(token);
        IntentManager manager = new IntentManager(vault);

        vault.configureIntentManager(address(manager));

        RiskOracle oracle = new RiskOracle(manager, nodes, quorum);
        manager.configureRiskOracle(address(oracle));

        vm.stopBroadcast();

        console2.log("MockUSDC:", address(token));
        console2.log("LiquidityVault:", address(vault));
        console2.log("IntentManager:", address(manager));
        console2.log("RiskOracle:", address(oracle));
        console2.log("Risk node quorum:");
        console2.log(uint256(quorum));

        for (uint256 i = 0; i < nodes.length; i++) {
            console2.log("Authorized node:", nodes[i]);
        }
    }

    /// @notice Reads the node set and quorum from the environment and checks them before any
    /// transaction is sent.
    /// @return nodes The four authorized node addresses.
    /// @return quorum The number of node signatures an assessment needs, 3 by default.
    function readConfig() public view returns (address[4] memory nodes, uint8 quorum) {
        for (uint256 i = 0; i < nodes.length; i++) {
            string memory name = nodeVariable(i);

            if (bytes(vm.envOr(name, string(""))).length == 0) {
                revert MissingEnvironmentVariable(name);
            }

            nodes[i] = vm.envAddress(name);

            if (nodes[i] == address(0)) {
                revert ZeroNodeAddress(name);
            }

            for (uint256 j = 0; j < i; j++) {
                if (nodes[j] == nodes[i]) {
                    revert DuplicateNodeAddress(name, nodeVariable(j));
                }
            }
        }

        uint256 value = vm.envOr("QUORUM", DEFAULT_QUORUM);

        if (value == 0 || value > nodes.length) {
            revert QuorumOutOfRange(value);
        }

        // forge-lint: disable-next-line(unsafe-typecast)
        quorum = uint8(value);
    }

    /// @notice Name of the environment variable that holds the address of a node.
    /// @param index Position of the node, starting at 0.
    /// @return The variable name, such as NODE_1_ADDRESS for index 0.
    function nodeVariable(uint256 index) public pure returns (string memory) {
        return string.concat("NODE_", vm.toString(index + 1), "_ADDRESS");
    }
}
