// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import { Test } from "forge-std/Test.sol";

import { DeployRiskLayer } from "../script/DeployRiskLayer.s.sol";

contract DeployRiskLayerTest is Test {
    DeployRiskLayer internal script;

    function setUp() public {
        script = new DeployRiskLayer();
    }

    // Forge runs tests in parallel and they share the environment, so all cases stay in one test.
    function testReadConfig() public {
        setNodes();
        vm.setEnv("QUORUM", "3");
        checkConfig(3);

        for (uint256 value = 1; value <= 4; value++) {
            vm.setEnv("QUORUM", vm.toString(value));
            checkConfig(value);
        }

        checkBadQuorum(0);
        checkBadQuorum(5);
        // 259 would be 3 as a uint8.
        checkBadQuorum(259);
        vm.setEnv("QUORUM", "3");

        for (uint256 i = 0; i < 4; i++) {
            string memory name = script.nodeVariable(i);

            vm.setEnv(name, "");
            vm.expectRevert(
                abi.encodeWithSelector(DeployRiskLayer.MissingEnvironmentVariable.selector, name)
            );
            script.readConfig();

            vm.setEnv(name, vm.toString(address(0)));
            vm.expectRevert(abi.encodeWithSelector(DeployRiskLayer.ZeroNodeAddress.selector, name));
            script.readConfig();

            vm.setEnv(name, "0x1234");
            vm.expectRevert();
            script.readConfig();

            setNodes();
        }

        vm.setEnv("NODE_4_ADDRESS", vm.toString(node(1)));
        vm.expectRevert(
            abi.encodeWithSelector(
                DeployRiskLayer.DuplicateNodeAddress.selector, "NODE_4_ADDRESS", "NODE_2_ADDRESS"
            )
        );
        script.readConfig();
    }

    function testNodeVariable() public view {
        assertEq(script.nodeVariable(0), "NODE_1_ADDRESS");
        assertEq(script.nodeVariable(3), "NODE_4_ADDRESS");
    }

    function testDefaultQuorum() public view {
        assertEq(script.DEFAULT_QUORUM(), 3);
    }

    function node(uint256 index) internal pure returns (address) {
        return address(uint160(0x1000 + index));
    }

    function setNodes() internal {
        for (uint256 i = 0; i < 4; i++) {
            vm.setEnv(script.nodeVariable(i), vm.toString(node(i)));
        }
    }

    function checkConfig(uint256 expectedQuorum) internal view {
        (address[4] memory nodes, uint8 quorum) = script.readConfig();

        assertEq(quorum, expectedQuorum);
        for (uint256 i = 0; i < 4; i++) {
            assertEq(nodes[i], node(i));
        }
    }

    function checkBadQuorum(uint256 value) internal {
        vm.setEnv("QUORUM", vm.toString(value));
        vm.expectRevert(abi.encodeWithSelector(DeployRiskLayer.QuorumOutOfRange.selector, value));
        script.readConfig();
    }
}
